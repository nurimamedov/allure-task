"""Task provenance, input boundaries and source discovery use cases."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_allure_task as fixtures
from helpers import git

task, MODULES = fixtures.task, fixtures.MODULES


class TaskBoundaryTest(unittest.TestCase):
    setUp = fixtures.AllureTaskTest.setUp

    def test_independent_modules_do_not_require_parameter_indices(self):
        scenario = self.context["cases"][0]["scenarios"][0]
        self.context["cases"].append({"id": 654321, "scenarios": [
            dict(scenario, module=MODULES[1])]})
        self.report["rows"].append(dict(self.report["rows"][0], module=MODULES[1], links=["654321"]))
        result = task.verify_run(self.context, self.report)
        self.assertTrue(result["all_passed"], result["problems"])

    def test_duplicate_report_rows_are_not_independent_execution(self):
        self.report["rows"].append(dict(self.report["rows"][0]))
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_removed_evidence_invalidates_saved_run(self):
        artifact = self.base / "deleted.xml"
        self.report["rows"][0]["evidence"] = [str(artifact)]
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_missing_evidence_key_cannot_bypass_saved_artifact_check(self):
        del self.report["rows"][0]["evidence"]
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_result_indices_are_strict_positive_integers(self):
        for value in (None, True, False, 0, -1, 1.0, "0", "-1", "01", "", [], {}):
            with self.subTest(value=value):
                context = copy.deepcopy(self.context)
                context["cases"][0]["scenarios"][0]["parameter"] = value
                self.assertFalse(task.verify_run(context, self.report)["evidence_consistent"])

    def test_invalid_json_shapes_never_traceback_or_pass(self):
        paths = [
            ("schema",), ("repository",), ("cases",), ("stand",),
            ("cases", 0), ("cases", 0, "scenarios"), ("cases", 0, "scenarios", 0),
            ("cases", 0, "scenarios", 0, "selector"), ("stand", "host"),
        ]
        report = self.base / "report.json"
        report.write_text(json.dumps(self.report))
        for path in paths:
            for value in (None, True, 23, [], {}):
                with self.subTest(path=path, value=value):
                    context = copy.deepcopy(self.context)
                    parent = context
                    for key in path[:-1]:
                        parent = parent[key]
                    parent[path[-1]] = value
                    self.dest.write_text(json.dumps(context))
                    result = subprocess.run([sys.executable, "-I", task.__file__, "verify-run",
                                             str(self.dest), str(report)], capture_output=True, text=True)
                    self.assertIn(result.returncode, (1, 2), result.stdout)
                    self.assertNotIn("Traceback", result.stderr)

    def test_init_never_follows_an_existing_output_symlink(self):
        link, target = self.base / "task-link.json", self.base / "uncreated.json"
        link.symlink_to(target)
        with self.assertRaises((ValueError, FileExistsError)):
            task.init_task(self.repo, ["123456"], {"billing": "2.4.0"}, link)
        self.assertTrue(link.is_symlink())
        self.assertFalse(target.exists())

    def test_snapshot_tracks_delete_rename_permissions_and_restoration(self):
        original = task.snapshot(self.repo)
        content = self.source.read_bytes()
        mode = self.source.stat().st_mode
        self.source.unlink()
        self.assertNotEqual(original["fingerprint"], task.snapshot(self.repo)["fingerprint"])
        self.source.write_bytes(content)
        self.source.chmod(mode)
        self.assertEqual(original, task.snapshot(self.repo))
        renamed = self.source.with_name("Renamed.kt")
        self.source.rename(renamed)
        self.assertNotEqual(original["fingerprint"], task.snapshot(self.repo)["fingerprint"])
        renamed.rename(self.source)
        self.source.chmod(mode | 0o100)
        self.assertNotEqual(original["fingerprint"], task.snapshot(self.repo)["fingerprint"])

    def test_snapshot_rejects_non_regular_tracked_source(self):
        self.source.unlink()
        self.source.mkdir()
        with self.assertRaisesRegex(ValueError, "non-regular"):
            task.snapshot(self.repo)

    def test_snapshot_does_not_follow_git_clean_filters(self):
        attributes = self.repo / ".gitattributes"
        attributes.write_text("*.kt filter=qa\n")
        git(str(self.repo), "config", "filter.qa.clean", "cat")
        git(str(self.repo), "add", ".")
        git(str(self.repo), "commit", "-qm", "filter fixture")
        original = task.snapshot(self.repo)
        self.source.write_text(self.source.read_text() + "// actual changed bytes\n")
        git(str(self.repo), "config", "filter.qa.clean", "git show HEAD:" + self.source.relative_to(self.repo).as_posix())
        self.assertNotEqual(original["fingerprint"], task.snapshot(self.repo)["fingerprint"])


class DiscoveryBoundaryTest(unittest.TestCase):
    setUp = fixtures.AllureTaskTest.setUp

    def test_comments_and_string_literals_are_not_cases_or_classes(self):
        self.source.write_text('''package demo
/* @AllureLink("999999")
class Ghost {}
*/
val text = """
@AllureLink("999999")
class AlsoGhost {}
"""
class Cases {
 // @AllureLink("999999")
 fun actual() {}
}
''')
        self.assertEqual(task.allure_lookup(str(self.repo), "999999"), [])

    def test_multiline_annotations_same_line_declarations_and_long_metadata(self):
        self.source.write_text('''package demo
@AllureLink(
 "123456"
)
class First {}
class Cases {
 @AllureLink("123456") fun one() {}
 @AllureLink("123456")
 @DisplayName("""
''' + "description line\n" * 20 + '''""")
 fun `длинное имя`() {}
}
''')
        self.assertEqual(task.allure_lookup(str(self.repo), "123456"),
                         [(self.mod, "demo.Cases#one"), (self.mod, "demo.Cases#длинное имя"),
                          (self.mod, "demo.First")])

    def test_each_top_level_and_nested_class_owns_its_methods(self):
        self.source.write_text('''package demo
class First { fun unrelated() {} }
class Second {
 @AllureLink("123456")
 fun selected() {}
 @Nested
 inner class Inner {
  @AllureLink("654321")
  fun nested() {}
 }
}
''')
        self.assertEqual(task.allure_lookup(str(self.repo), "123456"), [(self.mod, "demo.Second#selected")])
        self.assertEqual(task.allure_lookup(str(self.repo), "654321"), [(self.mod, "demo.Second$Inner#nested")])

    def test_default_package_has_no_leading_dot(self):
        self.source.write_text('@AllureLink("123456")\nclass Cases {}\n')
        self.assertEqual(task.allure_lookup(str(self.repo), "123456"), [(self.mod, "Cases")])

    def test_case_ids_are_exact_and_use_the_same_range_as_init(self):
        self.source.write_text('''package demo
class Cases {
 @AllureLink("1, 123456789_234567")
 fun one() {}
}
''')
        for case in ("1", "123456789", "234567"):
            with self.subTest(case=case):
                self.assertEqual(task.allure_lookup(str(self.repo), case), [(self.mod, "demo.Cases#one")])
        self.assertEqual(task.allure_lookup(str(self.repo), "23456"), [])

    def test_nested_block_comments_cannot_invent_cases(self):
        self.source.write_text('''package demo
/* outer /* inner */ @AllureLink("999999") class Ghost {} */
class Cases {
 /* comment /* nested */ @AllureLink("999999") fun ghost() {} */
 @AllureLink("123456") fun one() {}
}
''')
        self.assertEqual(task.allure_lookup(str(self.repo), "999999"), [])
        self.assertEqual(task.allure_lookup(str(self.repo), "123456"),
                         [(self.mod, "demo.Cases#one")])


if __name__ == "__main__":
    unittest.main()
