#!/usr/bin/env python3
"""Local spaced-retrieval records for study-kit. Python 3.10+, stdlib only."""
from __future__ import annotations

import argparse
import copy
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import uuid

import study_library as library

INTERVALS = (1, 3, 7, 16, 35, 75)
STATUSES = {"new", "learning", "mastered", "suspended"}
RECOVERY_NAME = ".study-kit.review-recovery.json"


def day(value=None):
    if value is None:
        return date.today()
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise library.LibraryError("Date must be YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise library.LibraryError("Date must use exact YYYY-MM-DD format")
    return parsed


def normal(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def course_files(root, course):
    name = library.name_ok(course)
    folder = library.safe(root, "课程", name)
    metadata = library.read_json(library.safe(root, "课程", name, "metadata.json"))
    if metadata.get("schema") != "study-kit.course.v1" or metadata.get("name") != name:
        raise library.LibraryError("Course metadata does not match the requested course")
    cards = library.safe(root, "课程", name, "复习", "卡片库.json")
    log = library.safe(root, "课程", name, "复习", "复习日志.jsonl")
    if not cards.is_file() or not log.is_file():
        raise library.LibraryError("Course review files are missing; repair course templates first")
    return folder, cards, log


def load_cards(path):
    try:
        cards = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise library.LibraryError(f"Cannot read card JSON: {path}: {exc}") from exc
    if not isinstance(cards, list):
        raise library.LibraryError("Card store must be a JSON list")
    ids = set()
    for card in cards:
        if not isinstance(card, dict) or not card.get("id"):
            raise library.LibraryError("Malformed card record")
        if card["id"] in ids:
            raise library.LibraryError("Duplicate card ID; inspect records before grading")
        ids.add(card["id"])
        if card.get("status") not in STATUSES:
            raise library.LibraryError("Card has an unknown status")
        for field in ("question", "answer", "created", "due"):
            if not isinstance(card.get(field), str) or not card[field].strip():
                raise library.LibraryError(f"Card requires a nonempty {field}")
        day(card["created"])
        day(card["due"])
        if (not isinstance(card.get("step"), int) or isinstance(card["step"], bool)
                or not 0 <= card["step"] < len(INTERVALS)):
            raise library.LibraryError("Card interval step is invalid")
        if card.get("interval_days") != INTERVALS[card["step"]]:
            raise library.LibraryError("Card interval and step disagree")
        for field in ("attempts", "consecutive_success"):
            value = card.get(field, 0)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise library.LibraryError(f"Card {field} must be a nonnegative integer")
    return cards


def ensure_no_recovery(root):
    if library.safe(root, RECOVERY_NAME).exists():
        raise library.LibraryError("An unfinished review transaction requires inspection; recovery record was preserved")


def replace_bytes(root, path, payload):
    library.safe(root, path.relative_to(root))
    fd, temporary = tempfile.mkstemp(prefix=".review-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        library.safe(root, path.relative_to(root))
        os.replace(temporary, path)
    finally:
        temporary_path = Path(temporary)
        if temporary_path.exists():
            temporary_path.unlink()


def commit(root, cards_path, log_path, cards, event):
    """Replace both snapshots; a crash leaves the shared lock and a recovery record."""
    old_cards = cards_path.read_bytes()
    old_log = log_path.read_bytes()
    # Fail before changing anything if an existing history cannot be preserved as UTF-8 JSONL.
    history = old_log.decode("utf-8-sig")
    for line in history.splitlines():
        if line.strip():
            json.loads(line)
    journal_path = library.safe(root, RECOVERY_NAME)
    journal = {
        "schema": "study-kit.review-recovery.v1",
        "cards": str(cards_path.relative_to(root)),
        "log": str(log_path.relative_to(root)),
        "previous_cards": old_cards.decode("utf-8-sig"),
        "previous_log": history,
        "event": event,
    }
    with journal_path.open("x", encoding="utf-8") as target:
        json.dump(journal, target, ensure_ascii=False)
        target.flush()
        os.fsync(target.fileno())
    cards_bytes = (json.dumps(cards, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    separator = b"" if not old_log or old_log.endswith(b"\n") else b"\n"
    log_bytes = old_log + separator + (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        replace_bytes(root, cards_path, cards_bytes)
        replace_bytes(root, log_path, log_bytes)
    except BaseException:
        try:
            replace_bytes(root, cards_path, old_cards)
            replace_bytes(root, log_path, old_log)
        except BaseException as recovery_error:
            raise library.LibraryError("Review commit and rollback failed; inspect the preserved recovery record") from recovery_error
        journal_path.unlink()
        raise
    journal_path.unlink()


def event_base(kind, course, card_id, current_day):
    return {"event_id": "REVIEW-" + uuid.uuid4().hex, "kind": kind,
            "date": current_day.isoformat(), "course": course, "card_id": card_id}


def latest_recorded_day(card):
    return max(day(card[key]) for key in ("created", "last_review_date", "last_state_date") if card.get(key))


def add_card(root, course, question, answer, knowledge="", on_date=None):
    current = day(on_date)
    if not question.strip() or not answer.strip():
        raise library.LibraryError("Question and answer must be nonempty")
    library.validate_library(root)
    with library.locked(root):
        ensure_no_recovery(root)
        _, cards_path, log_path = course_files(root, course)
        cards = load_cards(cards_path)
        for card in cards:
            if normal(card.get("question", "")) == normal(question) and normal(card.get("knowledge", "")) == normal(knowledge):
                return {"duplicate": True, "answer_matches": normal(card.get("answer", "")) == normal(answer),
                        "card": card, "existing_preserved": True}
        card = {"schema": "study-kit.card.v1", "id": "C-" + uuid.uuid4().hex,
                "question": question.strip(), "answer": answer.strip(), "knowledge": knowledge.strip(),
                "status": "new", "step": 0, "interval_days": 1,
                "due": (current + timedelta(days=1)).isoformat(), "created": current.isoformat(),
                "attempts": 0, "consecutive_success": 0,
                "last_scheduled_date": None, "last_review_date": None, "last_score": None}
        cards.append(card)
        event = event_base("card_added", course, card["id"], current)
        event["due"] = card["due"]
        commit(root, cards_path, log_path, cards, event)
        return {"duplicate": False, "card": card}


def due_cards(root, course=None, on_date=None, answers=False):
    current = day(on_date)
    library.validate_library(root)
    with library.locked(root):
        ensure_no_recovery(root)
        if course is None:
            folder = library.safe(root, "课程")
            names = []
            if folder.exists():
                for path in sorted(folder.iterdir()):
                    if library.is_link(path):
                        raise library.LibraryError("Courses contain a symlink or junction")
                    if path.is_dir() and library.safe(root, "课程", path.name, "metadata.json").is_file():
                        names.append(path.name)
        else:
            names = [course]
        result = []
        for name in names:
            _, cards_path, _ = course_files(root, name)
            for record in load_cards(cards_path):
                if record["status"] != "suspended" and day(record["due"]) <= current:
                    card = copy.deepcopy(record)
                    card["course"] = name
                    if not answers:
                        card.pop("answer", None)
                    result.append(card)
        result.sort(key=lambda card: (card["due"], card.get("attempts", 0), card["course"], card["id"]))
        return {"date": current.isoformat(), "count": len(result), "cards": result,
                "includes_mastered": True, "answers_included": bool(answers)}


def grade_card(root, course, card_id, score, on_date=None, practice=False, independent=False):
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 5:
        raise library.LibraryError("Score must be an integer from 0 through 5")
    current = day(on_date)
    library.validate_library(root)
    with library.locked(root):
        ensure_no_recovery(root)
        _, cards_path, log_path = course_files(root, course)
        cards = load_cards(cards_path)
        card = next((item for item in cards if item["id"] == card_id), None)
        if card is None:
            raise library.LibraryError("Card ID not found in this course")
        if card["status"] == "suspended":
            raise library.LibraryError("Card is suspended; explicitly resume it before grading")
        if current < latest_recorded_day(card):
            raise library.LibraryError("Cannot grade before the card's latest recorded date")
        before = copy.deepcopy(card)
        same_day = card.get("last_review_date") == current.isoformat()
        eligible = (not practice and independent and not same_day and day(card["due"]) <= current
                    and card.get("last_scheduled_date") != current.isoformat())
        reason = "practice" if practice else "same_day" if same_day else "not_independent" if not independent else "not_due"
        if not practice and score <= 2:
            card.update(status="learning", step=0, interval_days=1,
                        due=(current + timedelta(days=1)).isoformat(), consecutive_success=0,
                        last_scheduled_date=current.isoformat())
            reason = "failed_recall_reset"
        elif eligible:
            step = card["step"]
            if score == 3:
                successes = 0
            else:
                step = min(step + (1 if score == 4 else 2), len(INTERVALS) - 1)
                successes = card.get("consecutive_success", 0) + 1
            card.update(step=step, interval_days=INTERVALS[step],
                        due=(current + timedelta(days=INTERVALS[step])).isoformat(),
                        consecutive_success=successes,
                        status="mastered" if successes >= 3 else "learning",
                        last_scheduled_date=current.isoformat())
            reason = "scheduled_independent_recall"
        card.update(attempts=card.get("attempts", 0) + 1,
                    last_review_date=current.isoformat(), last_score=score)
        event = event_base("practice" if practice else "review", course, card_id, current)
        event.update(score=score, independent_declared=bool(independent), reason=reason,
                     before={key: before[key] for key in ("status", "step", "interval_days", "due")},
                     after={key: card[key] for key in ("status", "step", "interval_days", "due")})
        commit(root, cards_path, log_path, cards, event)
        return {"card": card, "reason": reason, "schedule_changed": event["before"] != event["after"],
                "independence_is_caller_declared": True}


def set_state(root, course, card_id, status, on_date=None):
    if status not in ("learning", "suspended"):
        raise library.LibraryError("State can only be learning (resume) or suspended")
    current = day(on_date)
    library.validate_library(root)
    with library.locked(root):
        ensure_no_recovery(root)
        _, cards_path, log_path = course_files(root, course)
        cards = load_cards(cards_path)
        card = next((item for item in cards if item["id"] == card_id), None)
        if card is None:
            raise library.LibraryError("Card ID not found in this course")
        if current < latest_recorded_day(card):
            raise library.LibraryError("State date precedes the latest recorded date")
        previous = card["status"]
        card["status"] = status
        card["last_state_date"] = current.isoformat()
        event = event_base("state_changed", course, card_id, current)
        event.update(previous_status=previous, status=status)
        commit(root, cards_path, log_path, cards, event)
        return {"card": card, "previous_status": previous}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--library", required=True, help="Managed study-kit library path")
    sub = result.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="Create a card or return an existing question/knowledge match")
    add.add_argument("--course", required=True)
    add.add_argument("--question", required=True)
    add.add_argument("--answer", required=True)
    add.add_argument("--knowledge", default="")
    add.add_argument("--date")
    due = sub.add_parser("due", help="List due cards, including mastered cards")
    due.add_argument("--course")
    due.add_argument("--date")
    due.add_argument("--answers", action="store_true", help="Include answers (off by default)")
    grade = sub.add_parser("grade", help="Record an actual answer and caller-assessed score")
    grade.add_argument("--course", required=True)
    grade.add_argument("--id", required=True)
    grade.add_argument("--score", required=True, type=int, choices=range(6))
    grade.add_argument("--date")
    grade.add_argument("--practice", action="store_true")
    grade.add_argument("--independent", action="store_true", help="Caller declares an unhinted recall")
    state = sub.add_parser("state", help="Explicitly suspend or resume a card")
    state.add_argument("--course", required=True)
    state.add_argument("--id", required=True)
    state.add_argument("--status", choices=("learning", "suspended"), required=True)
    state.add_argument("--date")
    return result


def main(argv=None):
    arguments = parser().parse_args(argv)
    try:
        root = library.library_root(arguments.library)
        if arguments.command == "add":
            output = add_card(root, arguments.course, arguments.question, arguments.answer,
                              arguments.knowledge, arguments.date)
        elif arguments.command == "due":
            output = due_cards(root, arguments.course, arguments.date, arguments.answers)
        elif arguments.command == "grade":
            output = grade_card(root, arguments.course, arguments.id, arguments.score,
                                arguments.date, arguments.practice, arguments.independent)
        else:
            output = set_state(root, arguments.course, arguments.id, arguments.status, arguments.date)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (library.LibraryError, OSError, ValueError, UnicodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
