#!/usr/bin/env python3
"""Local study-kit library operations. Python 3.10+, standard library only."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from contextlib import contextmanager
import unicodedata
import uuid

ASSETS = Path(__file__).resolve().parent.parent / "assets"
LIBRARY_SCHEMA = "study-kit.library.v1"
PAPER_SCHEMA = "study-kit.paper.v1"
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class LibraryError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        return data
    except (OSError, ValueError) as exc:
        raise LibraryError(f"Cannot read valid JSON: {path}: {exc}") from exc


def is_link(path):
    try:
        attrs = path.lstat().st_file_attributes if os.name == "nt" else 0
        return path.is_symlink() or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except FileNotFoundError:
        return False


def library_root(value):
    path = Path(value).expanduser().absolute()
    if is_link(path):
        raise LibraryError("Library root must be a real directory, not a symlink or junction")
    if path.exists() and not path.is_dir():
        raise LibraryError("Library path is not a directory")
    return path.resolve()


def safe(root, *parts):
    path = root.joinpath(*parts)
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise LibraryError("Target escapes library") from exc
    current = root
    for part in relative.parts:
        if part in ("..", "."):
            raise LibraryError("Traversal is not permitted")
        current = current / part
        if is_link(current):
            raise LibraryError(f"Refusing symlink/junction target: {current}")
    if not path.resolve().is_relative_to(root):
        raise LibraryError("Resolved target escapes library")
    return path


def name_ok(name):
    if not name or name != name.strip() or name.endswith((".", " ")) or name in (".", ".."):
        raise LibraryError("Name must be nonempty with no surrounding spaces or trailing dot")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.split(".", 1)[0].upper() in RESERVED:
        raise LibraryError("Name contains a path separator, control character, or reserved Windows name")
    return name


def atomic_json(root, path, data):
    safe(root, path.relative_to(root))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".study-kit-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as target:
            json.dump(data, target, ensure_ascii=False, indent=2)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        safe(root, path.relative_to(root))
        os.replace(temporary, path)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()


def validate_library(root):
    marker = safe(root, ".study-kit.json")
    if not marker.is_file() or read_json(marker).get("schema") != LIBRARY_SCHEMA:
        raise LibraryError("Not a managed study-kit library; initialize an empty directory first")


@contextmanager
def locked(root):
    path = safe(root, ".study-kit.write.lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise LibraryError("Library is locked; inspect the existing lock instead of deleting it automatically") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump({"pid": os.getpid(), "created_at": now()}, target)
        yield
    finally:
        path.unlink()


def copy_missing(root, source, destination):
    if not source.is_dir():
        raise LibraryError(f"Packaged template directory is missing: {source}")
    added = []
    for item in sorted(source.rglob("*")):
        if is_link(item):
            raise LibraryError("Packaged templates must not contain links")
        target = safe(root, destination.relative_to(root), item.relative_to(source))
        if item.is_dir():
            if target.exists() and not target.is_dir():
                raise LibraryError(f"Expected directory but found file: {target}")
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with item.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
            added.append(str(target.relative_to(root)))
    return added


def initialize(root):
    if root.exists() and any(root.iterdir()):
        validate_library(root)
    root.mkdir(parents=True, exist_ok=True)
    with locked(root):
        marker = safe(root, ".study-kit.json")
        if not marker.exists():
            atomic_json(root, marker, {"schema": LIBRARY_SCHEMA, "created_at": now()})
        added = copy_missing(root, ASSETS / "library", root)
    return {"library": str(root), "added_files": added, "preserved_existing": True}


def create_entity(root, kind, name):
    validate_library(root)
    name = name_ok(name)
    folder, schema, prefix = ("课程", "study-kit.course.v1", "COURSE-") if kind == "course" else ("科研", "study-kit.project.v1", "R-")
    with locked(root):
        destination = safe(root, folder, name)
        metadata = safe(root, folder, name, "metadata.json")
        if destination.exists():
            if not metadata.is_file():
                raise LibraryError("Existing directory has no managed metadata; no files were overwritten")
            data = read_json(metadata)
            if data.get("schema") != schema or data.get("name") != name:
                raise LibraryError("Existing entity metadata does not match this request")
        else:
            destination.mkdir(parents=True)
            data = {"schema": schema, "id": prefix + uuid.uuid4().hex[:12], "name": name, "created_at": now()}
            atomic_json(root, metadata, data)
        added = copy_missing(root, ASSETS / kind, destination)
    return {"id": data["id"], "name": name, "path": str(destination), "added_files": added}


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def normalize_doi(value):
    if not value:
        return None
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I).casefold()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", value):
        raise LibraryError("Invalid DOI format; no external verification was performed")
    return value


def normalize_arxiv(value):
    if not value:
        return None, None
    value = re.sub(r"^(?:https?://arxiv\.org/(?:abs|pdf)/|arxiv:\s*)", "", value.strip(), flags=re.I)
    value = re.sub(r"\.pdf$", "", value, flags=re.I)
    match = re.fullmatch(r"((?:\d{4}\.\d{4,5})|(?:[A-Za-z.-]+/\d{7}))(v\d+)?", value)
    if not match:
        raise LibraryError("Invalid arXiv identifier format")
    return match.group(1).casefold(), match.group(2)


def papers(root):
    directory = safe(root, "论文", "条目")
    if not directory.exists():
        return []
    records = []
    for entry in sorted(directory.iterdir()):
        if is_link(entry):
            raise LibraryError("Paper entries contain a symlink/junction")
        if not entry.is_dir():
            continue
        metadata = safe(root, entry.relative_to(root), "metadata.json")
        if metadata.exists():
            data = read_json(metadata)
            if data.get("schema") != PAPER_SCHEMA:
                raise LibraryError(f"Unrecognized paper schema: {metadata}")
            records.append((entry, data))
    return records


def union(original, incoming):
    result = list(original)
    for value in incoming:
        if value not in result:
            result.append(value)
    return result


def exclusive_copy(root, source, target, created):
    safe(root, target.relative_to(root))
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if digest(target) != digest(source):
            raise LibraryError(f"Archive collision; existing content preserved: {target}")
        return
    created.append(target)
    with source.open("rb") as reader, target.open("xb") as writer:
        shutil.copyfileobj(reader, writer)


def add_paper(root, args):
    validate_library(root)
    source = Path(args.file).expanduser().resolve(strict=True)
    if not source.is_file():
        raise LibraryError("Source must be a file")
    text_source = Path(args.text).expanduser().resolve(strict=True) if args.text else None
    if text_source:
        if not text_source.is_file():
            raise LibraryError("Extracted text must be a file")
        text_source.read_text(encoding="utf-8-sig")
    sha = digest(source)
    doi = normalize_doi(args.doi)
    arxiv, arxiv_version = normalize_arxiv(args.arxiv)
    with locked(root):
        records = papers(root)
        matches = []
        for entry, metadata in records:
            ids = metadata.get("identifiers", {})
            if any(v.get("content_sha256") == sha for v in metadata.get("versions", [])) or (doi and doi == ids.get("doi")) or (arxiv and arxiv == ids.get("arxiv")):
                matches.append((entry, metadata))
        if len(matches) > 1:
            raise LibraryError("Identifiers and content match different records; resolve manually without merging")
        created = []
        is_new = not matches
        if matches:
            entry, existing = matches[0]
            metadata = copy.deepcopy(existing)
            ids = metadata.get("identifiers", {})
            if (doi and ids.get("doi") and doi != ids["doi"]) or (arxiv and ids.get("arxiv") and arxiv != ids["arxiv"]):
                raise LibraryError("Conflicting identifiers for the same content or record; existing entry preserved")
        else:
            identifier = "P-" + uuid.uuid4().hex[:12]
            entry = safe(root, "论文", "条目", identifier)
            metadata = {"schema": PAPER_SCHEMA, "id": identifier, "title": args.title or source.stem, "title_source": "user_supplied" if args.title else "filename_inferred", "authors": args.author or [], "year": args.year, "identifiers": {"doi": None, "arxiv": None}, "identifier_verification": "not_independently_verified", "tags": [], "courses": [], "reading_status": "待阅读", "created_at": now(), "versions": []}
        metadata["identifiers"]["doi"] = metadata["identifiers"].get("doi") or doi
        metadata["identifiers"]["arxiv"] = metadata["identifiers"].get("arxiv") or arxiv
        warnings = []
        if args.title and metadata.get("title_source") == "filename_inferred":
            metadata["title"], metadata["title_source"] = args.title, "user_supplied"
        elif args.title and args.title != metadata["title"]:
            warnings.append("Existing title retained; inspect metadata before changing it")
        if args.author and not metadata.get("authors"):
            metadata["authors"] = args.author
        elif args.author and args.author != metadata.get("authors"):
            warnings.append("Existing author list retained")
        if args.year and not metadata.get("year"):
            metadata["year"] = args.year
        elif args.year and args.year != metadata.get("year"):
            warnings.append("Existing year retained")
        metadata["tags"] = union(metadata.get("tags", []), args.tag or [])
        metadata["courses"] = union(metadata.get("courses", []), args.course or [])
        version = next((v for v in metadata["versions"] if v["content_sha256"] == sha), None)
        version_added = version is None
        if version is None:
            archive = safe(root, "论文", "原文", metadata["id"], sha[:16] + "_" + source.name)
            version = {"content_sha256": sha, "archive_path": str(archive.relative_to(root)), "source_path": str(source), "original_name": source.name, "imported_at": now(), "publication_version": "unknown", "arxiv_version_as_supplied": arxiv_version, "texts": []}
            metadata["versions"].append(version)
        else:
            archive = safe(root, version["archive_path"])
        committed = False
        try:
            exclusive_copy(root, source, archive, created)
            if digest(archive) != sha:
                raise LibraryError("Source changed while importing; archived content was not committed")
            if text_source:
                text_sha = digest(text_source)
                text_target = safe(root, "论文", "文本", metadata["id"], text_sha + ".txt")
                exclusive_copy(root, text_source, text_target, created)
                if digest(text_target) != text_sha:
                    raise LibraryError("Extracted text changed while importing; update was not committed")
                existing_text = next((item for item in version.setdefault("texts", []) if item["content_sha256"] == text_sha), None)
                if existing_text is None:
                    version["texts"].append({"content_sha256": text_sha, "path": str(text_target.relative_to(root)), "source_path": str(text_source), "scope": args.text_scope, "scope_basis": "caller_declared_not_independently_verified", "imported_at": now()})
                elif existing_text.get("scope") != args.text_scope:
                    warnings.append("Existing extracted-text scope retained; review explicitly before changing it")
            entry.mkdir(parents=True, exist_ok=True)
            notes = safe(root, entry.relative_to(root), "阅读笔记.md")
            if not notes.exists():
                created.append(notes)
                with notes.open("x", encoding="utf-8") as target:
                    target.write(f"# {metadata['title']}\n\n论文 ID：{metadata['id']}\n\n阅读状态：尚未记录实际阅读。\n\n按需要使用论文阅读记录模板；书目信息与版本以 metadata.json 为准。\n")
            metadata["updated_at"] = now()
            atomic_json(root, safe(root, entry.relative_to(root), "metadata.json"), metadata)
            committed = True
        finally:
            if not committed:
                for item in reversed(created):
                    safe(root, item.relative_to(root))
                    if item.exists():
                        item.unlink()
    return {"id": metadata["id"], "path": str(entry), "new_entry": is_new, "version_added": version_added, "version_count": len(metadata["versions"]), "bibliography_verified": False, "warnings": warnings}


def normalize_text(value):
    return unicodedata.normalize("NFKC", value).casefold()


def snippet_hits(text, tokens, path, kind):
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        normalized = normalize_text(line)
        matched = [term for term in tokens if term in normalized]
        if matched:
            pos = min(normalized.index(term) for term in matched)
            start = max(0, pos - 50)
            hits.append({"path": str(path), "line": number, "kind": kind, "matched_terms": matched, "snippet": line[start:start + 220]})
    return hits


def eligible_files(root, base):
    if not base.exists():
        return
    for current, directories, filenames in os.walk(base, followlinks=False):
        directories[:] = [name for name in directories if not name.startswith((".", "_")) and not is_link(Path(current) / name) and name not in ("原文", "代码", "模板")]
        for name in filenames:
            path = Path(current) / name
            if name.startswith(".") or path.suffix.casefold() not in (".md", ".txt", ".json", ".jsonl") or is_link(path):
                continue
            yield safe(root, path.relative_to(root))


def search(root, args):
    validate_library(root)
    tokens = list(dict.fromkeys(normalize_text(item) for item in re.findall(r"[^\s,，;；]+", args.query) if item))
    if not tokens or args.limit < 1:
        raise LibraryError("Search needs nonempty query terms and a positive limit")
    results = []
    coverage = {"search_method": "local_keyword_substring", "paper_records_checked": 0, "paper_records_matching_filters": 0, "records_with_registered_text": 0, "records_with_searchable_text": 0, "text_scope_not_independently_verified": True, "unreadable_text_paths": []}
    if args.scope in ("all", "papers"):
        for entry, metadata in papers(root):
            coverage["paper_records_checked"] += 1
            texts = [text for version in metadata.get("versions", []) for text in version.get("texts", [])]
            if texts:
                coverage["records_with_registered_text"] += 1
            if args.course and args.course not in metadata.get("courses", []):
                continue
            if args.author and not any(normalize_text(args.author) in normalize_text(author) for author in metadata.get("authors", [])):
                continue
            if args.year and args.year != metadata.get("year"):
                continue
            if args.status and args.status != metadata.get("reading_status"):
                continue
            coverage["paper_records_matching_filters"] += 1
            hits = snippet_hits(json.dumps(metadata, ensure_ascii=False, indent=2), tokens, (entry / "metadata.json").relative_to(root), "metadata")
            notes_found = False
            for path in eligible_files(root, entry):
                if path.name == "metadata.json":
                    continue
                try:
                    content = path.read_text(encoding="utf-8-sig")
                    notes_found = True
                    hits.extend(snippet_hits(content, tokens, path.relative_to(root), "notes"))
                except (OSError, UnicodeError):
                    coverage["unreadable_text_paths"].append(str(path.relative_to(root)))
            scopes = []
            for text_info in texts:
                path = safe(root, text_info["path"])
                try:
                    content = path.read_text(encoding="utf-8-sig")
                    scopes.append(text_info.get("scope", "unknown"))
                    hits.extend(snippet_hits(content, tokens, path.relative_to(root), "extracted_text"))
                except (OSError, UnicodeError):
                    coverage["unreadable_text_paths"].append(str(path.relative_to(root)))
            if scopes:
                coverage["records_with_searchable_text"] += 1
            if hits:
                terms = sorted({term for hit in hits for term in hit["matched_terms"]})
                results.append({"kind": "paper", "id": metadata["id"], "title": metadata["title"], "path": str(entry.relative_to(root)), "matched_terms": terms, "coverage": {"metadata": True, "notes_file": notes_found, "searchable_text_scopes": sorted(set(scopes))}, "hits": sorted(hits, key=lambda h: h["kind"] == "metadata")[:5]})
    if args.scope in ("all", "courses", "research") and not (args.author or args.year):
        folders = ("课程", "科研") if args.scope == "all" else (("课程",) if args.scope == "courses" else ("科研",))
        for folder in folders:
            base = safe(root, folder)
            for path in eligible_files(root, base):
                relative = path.relative_to(root)
                if args.course and (folder != "课程" or len(relative.parts) < 2 or relative.parts[1] != args.course):
                    continue
                if args.status:
                    metadata_path = safe(root, folder, relative.parts[1], "metadata.json")
                    if not metadata_path.is_file() or read_json(metadata_path).get("status") != args.status:
                        continue
                try:
                    hits = snippet_hits(path.read_text(encoding="utf-8-sig"), tokens, relative, "saved_text")
                except (OSError, UnicodeError):
                    coverage["unreadable_text_paths"].append(str(relative))
                    continue
                if hits:
                    terms = sorted({term for hit in hits for term in hit["matched_terms"]})
                    results.append({"kind": "course" if folder == "课程" else "research", "path": str(relative), "matched_terms": terms, "hits": hits[:3]})
    results.sort(key=lambda item: (-len(item["matched_terms"]), item["path"]))
    return {"query": args.query, "scope": args.scope, "result_count_before_limit": len(results), "results": results[:args.limit], "coverage": coverage}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--library", required=True, help="Actual library root; default location is chosen by the agent")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize empty library or add missing templates to managed library")
    for kind in ("course", "project"):
        sub = commands.add_parser(kind)
        sub.add_argument("--name", required=True)
    paper = commands.add_parser("paper-add", help="Archive a local file, preserving sources and deduplicating versions")
    paper.add_argument("--file", required=True)
    paper.add_argument("--text", help="Optional already-extracted UTF-8 text")
    paper.add_argument("--text-scope", choices=("full", "excerpt", "unknown"), default="unknown")
    paper.add_argument("--title")
    paper.add_argument("--doi")
    paper.add_argument("--arxiv")
    paper.add_argument("--year", type=int)
    for field in ("author", "tag", "course"):
        paper.add_argument("--" + field, action="append")
    query = commands.add_parser("search", help="Search saved local text; not semantic search or PDF parsing")
    query.add_argument("--query", required=True)
    query.add_argument("--scope", choices=("all", "papers", "courses", "research"), default="all")
    query.add_argument("--course")
    query.add_argument("--author")
    query.add_argument("--year", type=int)
    query.add_argument("--status")
    query.add_argument("--limit", type=int, default=5)
    return result


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        root = library_root(args.library)
        if args.command == "init":
            result = initialize(root)
        elif args.command in ("course", "project"):
            result = create_entity(root, args.command, args.name)
        elif args.command == "paper-add":
            result = add_paper(root, args)
        else:
            result = search(root, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (LibraryError, OSError, UnicodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
