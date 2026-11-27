"""Behavioral checks for card storage, retrieval scheduling, and safe mutation."""
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import review_cards as cards
import study_library as library


class CardTests(unittest.TestCase):
    def setUp(self):
        validation = Path(__file__).resolve().parents[2] / "validation"
        validation.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="review-test-", dir=validation)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "学习库"
        library.initialize(self.root)
        library.create_entity(self.root, "course", "高等数学")

    def add(self):
        return cards.add_card(self.root, "高等数学", "导数的定义是什么？", "差商的极限", "导数", "2026-11-15")["card"]

    def read(self):
        return json.loads((self.root / "课程/高等数学/复习/卡片库.json").read_text(encoding="utf-8"))

    def test_duplicate_preserves_original_and_existing_notes(self):
        first = self.add()
        note = self.root / "课程/高等数学/笔记/我的笔记.md"
        note.write_text("我的原始思路", encoding="utf-8")
        repeated = cards.add_card(self.root, "高等数学", "  导数的定义是什么？ ", "不同答案", "导数", "2026-11-16")
        self.assertTrue(repeated["duplicate"])
        self.assertFalse(repeated["answer_matches"])
        self.assertEqual(first["id"], repeated["card"]["id"])
        self.assertEqual(self.read()[0]["answer"], "差商的极限")
        self.assertEqual(note.read_text(encoding="utf-8"), "我的原始思路")
        self.assertEqual(len(self.read()), 1)

    def test_initial_due_date_and_default_no_answer(self):
        self.add()
        self.assertEqual(cards.due_cards(self.root, on_date="2026-11-15")["count"], 0)
        due = cards.due_cards(self.root, on_date="2026-11-16")
        self.assertEqual(due["count"], 1)
        self.assertNotIn("answer", due["cards"][0])
        self.assertIn("answer", cards.due_cards(self.root, on_date="2026-11-16", answers=True)["cards"][0])

    def test_no_early_hinted_practice_or_same_day_acceleration(self):
        card = self.add()
        early = cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-15", independent=True)
        self.assertFalse(early["schedule_changed"])
        hinted = cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-16")
        self.assertFalse(hinted["schedule_changed"])
        repeated = cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-16", independent=True)
        self.assertFalse(repeated["schedule_changed"])
        practice = cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-17", practice=True, independent=True)
        self.assertFalse(practice["schedule_changed"])
        self.assertEqual(practice["card"]["due"], "2026-11-16")

    def test_spaced_success_mastered_card_remains_due(self):
        card = self.add()
        current = "2026-11-16"
        for _ in range(3):
            result = cards.grade_card(self.root, "高等数学", card["id"], 4, current, independent=True)
            current = result["card"]["due"]
        self.assertEqual(result["card"]["status"], "mastered")
        self.assertEqual(result["card"]["consecutive_success"], 3)
        self.assertEqual(cards.due_cards(self.root, on_date=current)["count"], 1)
        self.assertLessEqual(result["card"]["interval_days"], 75)

    def test_failure_resets_but_explicit_practice_only_records(self):
        card = self.add()
        success = cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-16", independent=True)
        practice = cards.grade_card(self.root, "高等数学", card["id"], 0, "2026-11-17", practice=True)
        self.assertEqual(practice["card"]["due"], success["card"]["due"])
        failed = cards.grade_card(self.root, "高等数学", card["id"], 1, "2026-11-18")
        self.assertEqual(failed["card"]["status"], "learning")
        self.assertEqual(failed["card"]["interval_days"], 1)
        self.assertEqual(failed["card"]["due"], "2026-11-19")
        self.assertEqual(failed["card"]["consecutive_success"], 0)

    def test_difficult_independent_recall_repeats_interval(self):
        card = self.add()
        first = cards.grade_card(self.root, "高等数学", card["id"], 4, "2026-11-16", independent=True)
        difficult = cards.grade_card(self.root, "高等数学", card["id"], 3, first["card"]["due"], independent=True)
        self.assertEqual(difficult["card"]["interval_days"], first["card"]["interval_days"])
        self.assertEqual(difficult["card"]["consecutive_success"], 0)
        self.assertEqual((date.fromisoformat(difficult["card"]["due"]) - date.fromisoformat(first["card"]["due"])).days, 3)

    def test_suspension_explicitly_excludes_and_resume_preserves_schedule(self):
        card = self.add()
        cards.set_state(self.root, "高等数学", card["id"], "suspended", "2026-11-16")
        self.assertEqual(cards.due_cards(self.root, on_date="2026-11-17")["count"], 0)
        with self.assertRaises(library.LibraryError):
            cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-17", independent=True)
        resumed = cards.set_state(self.root, "高等数学", card["id"], "learning", "2026-11-17")
        self.assertEqual(resumed["card"]["due"], "2026-11-16")
        self.assertEqual(cards.due_cards(self.root, on_date="2026-11-17")["count"], 1)

    def test_traversal_reserved_names_and_unmanaged_library_refused(self):
        for name in ("../其他", "..\\其他", "CON", "数学/其他"):
            with self.subTest(name=name), self.assertRaises(library.LibraryError):
                cards.add_card(self.root, name, "问", "答", on_date="2026-11-15")
        unmanaged = Path(self.temporary.name) / "不是学习库"
        unmanaged.mkdir()
        with self.assertRaises(library.LibraryError):
            cards.add_card(unmanaged, "高等数学", "问", "答", on_date="2026-11-15")
        self.assertEqual(list(unmanaged.iterdir()), [])

    def test_existing_lock_and_recovery_record_are_not_removed(self):
        lock = self.root / ".study-kit.write.lock"
        lock.write_text("existing owner", encoding="utf-8")
        with self.assertRaises(library.LibraryError):
            self.add()
        self.assertEqual(lock.read_text(encoding="utf-8"), "existing owner")
        lock.unlink()
        journal = self.root / cards.RECOVERY_NAME
        journal.write_text("inspection required", encoding="utf-8")
        with self.assertRaises(library.LibraryError):
            self.add()
        self.assertTrue(journal.exists())

    def test_date_and_score_errors_do_not_modify_cards(self):
        card = self.add()
        before = self.read()
        for date_string in ("2026-02-30", "20261116", "2026-11-14"):
            with self.subTest(date=date_string), self.assertRaises(library.LibraryError):
                cards.grade_card(self.root, "高等数学", card["id"], 4, date_string, independent=True)
        for score in (-1, 6, True):
            with self.subTest(score=score), self.assertRaises(library.LibraryError):
                cards.grade_card(self.root, "高等数学", card["id"], score, "2026-11-16", independent=True)
        self.assertEqual(before, self.read())

    def test_malformed_card_is_refused_without_rewriting(self):
        self.add()
        state_path = self.root / "课程/高等数学/复习/卡片库.json"
        malformed = self.read()
        malformed[0]["due"] = None
        state_path.write_text(json.dumps(malformed, ensure_ascii=False), encoding="utf-8")
        before = state_path.read_bytes()
        with self.assertRaises(library.LibraryError):
            cards.due_cards(self.root, on_date="2026-11-16")
        self.assertEqual(state_path.read_bytes(), before)

    def test_commit_failure_rolls_back_card_and_history(self):
        card = self.add()
        state_path = self.root / "课程/高等数学/复习/卡片库.json"
        log_path = self.root / "课程/高等数学/复习/复习日志.jsonl"
        old_state, old_log = state_path.read_bytes(), log_path.read_bytes()
        original = cards.replace_bytes
        failure_count = 0

        def failing_once(root, target, payload):
            nonlocal failure_count
            if target == log_path and failure_count == 0:
                failure_count += 1
                raise OSError("simulated write failure")
            return original(root, target, payload)

        with mock.patch.object(cards, "replace_bytes", side_effect=failing_once):
            with self.assertRaises(OSError):
                cards.grade_card(self.root, "高等数学", card["id"], 5, "2026-11-16", independent=True)
        self.assertEqual(state_path.read_bytes(), old_state)
        self.assertEqual(log_path.read_bytes(), old_log)
        self.assertFalse((self.root / cards.RECOVERY_NAME).exists())

    def test_cli_round_trip_unicode(self):
        arguments = [sys.executable, "-X", "utf8", "-B", str(SCRIPTS / "review_cards.py"),
                     "--library", str(self.root), "add", "--course", "高等数学", "--question", "何为极限？",
                     "--answer", "给定精度下的趋近", "--date", "2026-11-15"]
        result = subprocess.run(arguments, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["card"]["question"], "何为极限？")


if __name__ == "__main__":
    unittest.main()
