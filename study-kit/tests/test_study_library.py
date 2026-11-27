"""Behavioral integrity tests for local library initialization/import/search."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SKILL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("study_library", SKILL / "scripts" / "study_library.py")
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
VALIDATION = SKILL.parent / "validation"


class LibraryTests(unittest.TestCase):
    def setUp(self):
        VALIDATION.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="library-test-", dir=VALIDATION)
        self.base = Path(self.temporary.name)
        self.root = library.library_root(self.base / "学习库")
        self.assets = self.base / "assets"
        for relative, content in {
            "library/README.md": "# 学习库\n",
            "library/学习者档案.md": "待补充\n",
            "course/笔记/索引.md": "# 课程笔记\n",
            "course/复习/卡片库.json": "[]\n",
            "project/课题卡.md": "# 课题\n",
        }.items():
            path = self.assets / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.original_assets = library.ASSETS
        library.ASSETS = self.assets

    def tearDown(self):
        library.ASSETS = self.original_assets
        self.assertTrue(self.base.resolve().is_relative_to(VALIDATION.resolve()))
        self.temporary.cleanup()

    def init(self):
        library.initialize(self.root)

    def file(self, name, content):
        path = self.base / name
        path.write_bytes(content.encode("utf-8"))
        return path

    def paper(self, path, *arguments):
        args = library.parser().parse_args(["--library", str(self.root), "paper-add", "--file", str(path), *arguments])
        return library.add_paper(self.root, args)

    def query(self, text, *arguments):
        args = library.parser().parse_args(["--library", str(self.root), "search", "--query", text, *arguments])
        return library.search(self.root, args)

    def test_repeated_init_preserves_user_work_and_repairs_missing_template(self):
        self.init()
        notes = self.root / "学习者档案.md"
        notes.write_text("用户已经填好的档案", encoding="utf-8")
        (self.root / "README.md").unlink()
        result = library.initialize(self.root)
        self.assertEqual(notes.read_text(encoding="utf-8"), "用户已经填好的档案")
        self.assertTrue((self.root / "README.md").is_file())
        self.assertIn("README.md", result["added_files"])

    def test_nonempty_unmanaged_directory_is_not_adopted(self):
        self.root.mkdir()
        note = self.root / "已有成果.md"
        note.write_text("保留", encoding="utf-8")
        with self.assertRaises(library.LibraryError):
            self.init()
        self.assertEqual(note.read_text(encoding="utf-8"), "保留")
        self.assertFalse((self.root / ".study-kit.json").exists())

    def test_unsafe_names_do_not_escape_library(self):
        self.init()
        for name in ("../outside", "..\\outside", "CON", "nul.txt", "课程.", "a:b"):
            with self.subTest(name=name), self.assertRaises(library.LibraryError):
                library.create_entity(self.root, "course", name)
        self.assertFalse((self.base / "outside").exists())

    def test_course_and_project_are_idempotent_without_replacing_notes(self):
        self.init()
        course = library.create_entity(self.root, "course", "高等数学")
        note = Path(course["path"]) / "笔记" / "索引.md"
        note.write_text("我的特征值笔记", encoding="utf-8")
        second = library.create_entity(self.root, "course", "高等数学")
        self.assertEqual(course["id"], second["id"])
        self.assertEqual(note.read_text(encoding="utf-8"), "我的特征值笔记")
        project = library.create_entity(self.root, "project", "毕业论文")
        self.assertEqual(library.read_json(Path(project["path"]) / "metadata.json")["name"], "毕业论文")

    def test_unmanaged_course_is_not_overwritten(self):
        self.init()
        path = self.root / "课程" / "数学"
        path.mkdir(parents=True)
        original = path / "笔记.md"
        original.write_text("原文", encoding="utf-8")
        with self.assertRaises(library.LibraryError):
            library.create_entity(self.root, "course", "数学")
        self.assertEqual(original.read_text(encoding="utf-8"), "原文")

    def test_same_content_deduplicates_preserving_original_and_notes(self):
        self.init()
        source = self.file("论文.pdf", "原始论文内容")
        before = source.read_bytes()
        first = self.paper(source, "--title", "矩阵方法")
        notes = Path(first["path"]) / "阅读笔记.md"
        notes.write_text("我读到第三节", encoding="utf-8")
        second_source = self.file("改名副本.pdf", "原始论文内容")
        second = self.paper(second_source)
        self.assertEqual(first["id"], second["id"])
        self.assertFalse(second["new_entry"])
        self.assertFalse(second["version_added"])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(notes.read_text(encoding="utf-8"), "我读到第三节")
        self.assertEqual(len(library.papers(self.root)), 1)

    def test_normalized_identifier_groups_versions_but_preserves_bibliography(self):
        self.init()
        first = self.paper(self.file("v1.pdf", "第一版"), "--doi", "https://doi.org/10.1234/Example", "--title", "Original Title", "--author", "A", "--year", "2024")
        second = self.paper(self.file("v2.pdf", "第二版"), "--doi", "10.1234/example", "--title", "Changed Title", "--author", "B", "--year", "2025")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["version_count"], 2)
        data = library.read_json(Path(second["path"]) / "metadata.json")
        self.assertEqual(data["title"], "Original Title")
        self.assertEqual(data["authors"], ["A"])
        self.assertEqual(data["year"], 2024)
        self.assertEqual(data["identifier_verification"], "not_independently_verified")

    def test_conflicting_identifiers_do_not_merge_identical_content(self):
        self.init()
        source = self.file("paper.pdf", "同一内容")
        first = self.paper(source, "--doi", "10.1234/first")
        original = (Path(first["path"]) / "metadata.json").read_bytes()
        with self.assertRaises(library.LibraryError):
            self.paper(source, "--doi", "10.1234/other")
        self.assertEqual((Path(first["path"]) / "metadata.json").read_bytes(), original)
        self.assertEqual(len(library.papers(self.root)), 1)

    def test_different_records_are_not_silently_merged_by_mixed_identity(self):
        self.init()
        first_source = self.file("a.pdf", "论文A")
        second_source = self.file("b.pdf", "论文B")
        self.paper(first_source, "--doi", "10.1234/a")
        self.paper(second_source, "--doi", "10.1234/b")
        with self.assertRaises(library.LibraryError):
            self.paper(second_source, "--doi", "10.1234/a")
        self.assertEqual(len(library.papers(self.root)), 2)

    def test_late_extracted_excerpt_is_searchable_with_truthful_scope_and_filters(self):
        self.init()
        source = self.file("method.pdf", "not actually parsed")
        first = self.paper(source, "--title", "优化方法", "--author", "Ada", "--year", "2024", "--course", "机器学习")
        text = self.file("片段.txt", "第一段\n梯度下降使用 gradient steps。\n这是方法的一小段。")
        second = self.paper(source, "--text", str(text), "--text-scope", "excerpt")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["version_count"], 1)
        result = self.query("梯度下降 GRADIENT", "--scope", "papers", "--author", "ada", "--year", "2024", "--course", "机器学习")
        self.assertEqual(len(result["results"]), 1)
        hit = result["results"][0]
        self.assertEqual(hit["coverage"]["searchable_text_scopes"], ["excerpt"])
        self.assertEqual(hit["hits"][0]["kind"], "extracted_text")
        self.assertEqual(hit["hits"][0]["line"], 2)
        self.assertFalse(self.query("梯度下降", "--author", "Other")["results"])

    def test_no_pdf_fulltext_is_claimed_without_extracted_text(self):
        self.init()
        self.paper(self.file("body.pdf", "这个PDF的内容不会被脚本抽取"), "--title", "线性代数")
        result = self.query("线性代数", "--scope", "papers")
        self.assertEqual(result["coverage"]["records_with_searchable_text"], 0)
        self.assertEqual(result["results"][0]["coverage"]["searchable_text_scopes"], [])
        self.assertEqual(self.query("不会被脚本抽取", "--scope", "papers")["results"], [])

    def test_missing_extracted_file_is_not_counted_as_searchable_text(self):
        self.init()
        text = self.file("excerpt.txt", "关键词")
        result = self.paper(self.file("paper.pdf", "PDF"), "--title", "关键词论文", "--text", str(text), "--text-scope", "excerpt")
        data = library.read_json(Path(result["path"]) / "metadata.json")
        (self.root / data["versions"][0]["texts"][0]["path"]).unlink()
        found = self.query("关键词", "--scope", "papers")
        self.assertEqual(found["coverage"]["records_with_registered_text"], 1)
        self.assertEqual(found["coverage"]["records_with_searchable_text"], 0)
        self.assertEqual(len(found["coverage"]["unreadable_text_paths"]), 1)

    def test_lock_is_not_deleted_or_bypassed(self):
        self.init()
        lock = self.root / ".study-kit.write.lock"
        lock.write_text("existing other writer", encoding="utf-8")
        with self.assertRaises(library.LibraryError):
            library.create_entity(self.root, "course", "课程")
        self.assertEqual(lock.read_text(encoding="utf-8"), "existing other writer")

    def test_linked_target_is_not_followed_for_writes(self):
        self.init()
        outside = self.base / "outside"
        outside.mkdir()
        linked = self.root / "课程"
        try:
            linked.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symbolic links is not permitted in this environment")
        with self.assertRaises(library.LibraryError):
            library.create_entity(self.root, "course", "数学")
        self.assertFalse((outside / "数学").exists())


if __name__ == "__main__":
    unittest.main()
