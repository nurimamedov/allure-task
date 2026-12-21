"""Local-only checks: source provenance, CASE coverage and unpublished worktrees."""
from contextlib import redirect_stdout
import copy
import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from helpers import git, load

task = load("allure_task", "scripts/task.py")
MODULES = ["service-a/integration-tests", "service-b/integration-tests"]


class AllureTaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.repo = self.base / "autotest-run-local"
        subprocess.run(["git", "init", "-q", "-b", "feature/local", str(self.repo)], check=True)
        self.mod = MODULES[0]
        self.source = self.repo / self.mod / "src/test/kotlin/Cases.kt"
        self.source.parent.mkdir(parents=True)
        self.source.write_text('package demo\nclass Cases {\n'
                               ' @AllureLink("123456")\n fun one() {}\n'
                               ' @AllureLink("123456")\n fun two() {}\n}\n')
        (self.repo / ".gitignore").write_text("**/target/\n.scratch/\n")
        git(str(self.repo), "add", ".")
        git(str(self.repo), "commit", "-qm", "fixture")
        self.dest = self.base / "task.json"
        task.init_task(self.repo, ["123456"], {"billing": "2.4.0"}, self.dest)
        self.context = json.loads(self.dest.read_text())
        self.context["stand"]["host"] = "stand.example.test"
        self.context["cases"][0]["scenarios"] = [{"case": "CASE1", "module": self.mod, "selector": "demo.Cases#one"}]
        source = task.snapshot(self.repo)
        evidence = self.base / "fixture.xml"
        evidence.write_text('<testsuite><testcase classname="demo.Cases" name="one()"/></testsuite>')
        self.report = {
            "meta": {"host": "stand.example.test", "source": source,
                     "source_after": source, "exit_code": 0},
            "rows": [{"module": self.mod, "cls": "demo.Cases", "name": "one", "idx": None, "status": "passed",
                      "evidence": [str(evidence)]}],
        }

    def test_verify_reports_each_parameter_and_saved_result_without_claiming_message_content(self):
        self.context["cases"][0]["scenarios"] = [
            {"case": f"CASE{i}", "module": self.mod, "selector": "demo.Cases#one", "parameter": str(i)}
            for i in range(1, 7)]
        self.report["rows"] = [dict(self.report["rows"][0], idx=i, display=f"CASE{i}") for i in range(1, 7)]
        result = task.verify_run(self.context, self.report)
        self.assertTrue(result["all_passed"])
        self.assertEqual([item["case"] for item in result["scenarios"]], [f"CASE{i}" for i in range(1, 7)])
        self.assertEqual(result["scenarios"][0]["results"][0]["artifacts"]["other"], self.report["rows"][0]["evidence"])
        self.assertIn("not proof", result["note"])
        self.report["rows"].pop()
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_init_cli_takes_named_targets_and_builds_card_link_from_environment(self):
        out = self.base / "cli-task.json"
        cmd = [sys.executable, "-I", task.__file__, "init", "--repo", str(self.repo), "--case", "123456",
               "--target", "billing=2.4.0", "--target", "catalog=1.7", "--out", str(out)]
        env = dict(os.environ, ALLURE_URL="https://allure.example.com/", ALLURE_PROJECT_ID="7")
        result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(out.read_text())
        self.assertEqual(saved["target"], {"billing": "2.4.0", "catalog": "1.7"})
        self.assertEqual(saved["cases"][0]["url"], "https://allure.example.com/project/7/test-cases/123456")
        for bad in (["--target", "billing"], ["--target", "=2.4.0"], []):
            with self.subTest(bad=bad):
                broken = cmd[:7] + bad + ["--out", str(self.base / "bad.json")]
                self.assertEqual(subprocess.run(broken, capture_output=True, text=True).returncode, 2)

    def test_stand_modes_and_target_ref(self):
        for mode in ("none", "real-only"):
            stand = {"mode": mode, "host": "mock"}
            self.assertTrue(task.stand_problem(stand))
            self.assertIsNone(task.stand_problem(dict(stand, host="")))
            self.context["stand"] = stand
            self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])
        self.assertTrue(task.stand_problem({"mode": "typo"}))
        self.assertTrue(task.stand_problem({"mode": "none"}, for_run=True))
        self.assertIsNone(task.stand_problem(dict(mode="real-only", host="demo", kind="real",
                                                  kind_evidence="registry demo"), for_run=True))
        self.assertIsNone(task.stand_problem({"host": "legacy"}))
        out = self.base / "new-task.json"
        with self.assertRaisesRegex(ValueError, "refs/heads/release/1.22.0:refs/remotes/origin/release/1.22.0"):
            task.init_task(self.repo, ["123456"], {}, out, "none", "release/1.22.0")
        self.assertFalse(out.exists())
        git(str(self.repo), "update-ref", "refs/remotes/origin/release/1.22.0", "HEAD")
        task.init_task(self.repo, ["123456"], {}, out, "none", "release/1.22.0")
        saved = json.loads(out.read_text())
        self.assertEqual(saved["stand"], {"host": "", "mode": "none"})
        self.assertEqual(saved["mr"]["target_branch"], "release/1.22.0")

    def test_final_review_cli_requires_matching_assertion_evidence(self):
        base = self.context["source_at_start"]["head"]
        self.source.write_text(self.source.read_text().replace("fun one() {}", "@Test\n fun one() { assertTrue(response.visible) }"))
        git(str(self.repo), "commit", "-qam", "local change")
        sha = subprocess.check_output(["git", "-C", self.repo, "rev-parse", "HEAD"], text=True).strip()
        path = str(self.source.relative_to(self.repo))
        self.context["sources"] = [dict(id="spec", kind="spec", revision=1)]
        self.context["cases"][0]["scenarios"][0].update(expected="present", sources=["spec"])
        key = dict(path=path, case="123456/CASE1", assertion="present")
        self.context["expectation_matrix"] = [dict(key, strength="exact", detection="proven", expected="present")]
        self.dest.write_text(json.dumps(self.context))
        pair = dict(key, sha=sha, control=True, invalid=False, control_passed=True, invalid_passed=False,
                    evidence="Static trace at Cases.kt:5")
        pair_path = self.base / "pairs.json"
        command = [sys.executable, "-IB", str(Path(task.__file__).with_name("review_lint.py")),
                   "--repo", str(self.repo), "--base", base, "--task", str(self.dest)]
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
        for change, expected in [({}, 0), ({"invalid_passed": True}, 1), ({"sha": base}, 2)]:
            pair_path.write_text(json.dumps([dict(pair, **change)]))
            proc = subprocess.run(command + ["--counterexamples", str(pair_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)

    def test_init_keeps_all_matches_and_unresolved_cases(self):
        matches = self.context["cases"][0]["matches"]
        self.assertEqual([m["selector"] for m in matches], ["demo.Cases#one", "demo.Cases#two"])
        out = self.repo / ".scratch/task.json"
        result = task.init_task(self.repo, ["999999", "999999"], {"billing": "2.4.0"}, out)
        self.assertEqual(result["cases"], [{"id": 999999, "matches": []}])

    def test_init_refuses_overwrite_and_unignored_output_and_url(self):
        before = self.dest.read_bytes()
        for output, case in ((self.dest, "123456"), (self.repo / "task.json", "123456"),
                             (self.base / "url.json", "https://allure/launch/1")):
            with self.subTest(output=output), self.assertRaises(ValueError):
                task.init_task(self.repo, [case], {"billing": "2.4.0"}, output)
        self.assertEqual(self.dest.read_bytes(), before)
        self.assertFalse((self.repo / "task.json").exists())

    def test_snapshot_detects_dirty_staged_and_untracked_sources(self):
        clean = task.snapshot(self.repo)
        self.source.write_text(self.source.read_text() + "// edited\n")
        edited = task.snapshot(self.repo)
        self.assertNotEqual(clean["fingerprint"], edited["fingerprint"])
        self.assertTrue(edited["dirty"])
        git(str(self.repo), "add", str(self.source))
        self.assertEqual(edited, task.snapshot(self.repo))
        (self.repo / "new.kt").write_text("class New")
        self.assertNotEqual(edited["fingerprint"], task.snapshot(self.repo)["fingerprint"])

    def test_snapshot_ignores_build_outputs(self):
        before = task.snapshot(self.repo)
        generated = self.repo / "target/generated"
        generated.parent.mkdir()
        generated.write_text("build output")
        self.assertEqual(before, task.snapshot(self.repo))

    def test_snapshot_hashes_symlink_without_reading_external_target(self):
        external = self.base / "external"
        external.write_text("first")
        link = self.repo / "external-link"
        link.symlink_to(external)
        before = task.snapshot(self.repo)
        external.write_text("changed outside repo")
        self.assertEqual(before, task.snapshot(self.repo))
        link.unlink()
        link.symlink_to(self.base / "another-target")
        self.assertNotEqual(before, task.snapshot(self.repo))

    def test_snapshot_detects_edits_hidden_from_git_diff(self):
        git(str(self.repo), "update-index", "--assume-unchanged", str(self.source))
        self.source.write_text(self.source.read_text() + "// hidden edit\n")
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_same_test_name_in_another_module_is_not_coverage(self):
        self.context["cases"][0]["scenarios"][0]["module"] = self.mod
        self.report["rows"][0]["module"] = MODULES[1]
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_null_parameter_cannot_prove_parameterized_case(self):
        self.context["cases"][0]["scenarios"][0]["parameter"] = None
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_boolean_or_conflicting_verdict_cannot_pass(self):
        for value in (True, False, 1):
            with self.subTest(value=value):
                self.report["meta"]["exit_code"] = value
                self.assertFalse(task.verify_run(self.context, self.report)["all_passed"])

    def test_verified_failed_run_is_not_green(self):
        self.assertTrue(task.verify_run(self.context, self.report)["all_passed"])
        self.report["rows"][0]["status"] = "failed"
        self.report["meta"]["exit_code"] = 1
        result = task.verify_run(self.context, self.report)
        self.assertTrue(result["evidence_consistent"])
        self.assertFalse(result["all_passed"])
        self.assertEqual(result["counts"], {"failed": 1})

    def test_stale_dirty_content_and_new_head_reject_old_report(self):
        self.source.write_text(self.source.read_text() + "// new source\n")
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])
        git(str(self.repo), "add", ".")
        git(str(self.repo), "commit", "-qm", "changed")
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_malformed_input_fails_with_validation_error(self):
        for context, report in (([], self.report), (self.context, []),
                                (self.context, {"meta": [], "rows": []}),
                                ({**self.context, "cases": [None]}, self.report),
                                ({**self.context, "stand": {"host": []}}, self.report)):
            with self.subTest(context=context, report=report), self.assertRaises(ValueError):
                task.verify_run(context, report)

    def test_incomplete_evidence_cannot_pass(self):
        variants = []
        for key in ("source", "source_after", "exit_code"):
            r = copy.deepcopy(self.report)
            del r["meta"][key]
            variants.append(r)
        for key, value in (("host", "another.host"), ("exit_code", 2)):
            r = copy.deepcopy(self.report)
            r["meta"][key] = value
            variants.append(r)
        for row in (None, {"status": "skipped"}, {"disagree": True}, {"name": "other"}):
            r = copy.deepcopy(self.report)
            if row is None:
                r["rows"] = []
            else:
                r["rows"][0].update(row)
            variants.append(r)
        for report in variants:
            with self.subTest(report=report):
                result = task.verify_run(self.context, report)
                self.assertFalse(result["evidence_consistent"])
                self.assertFalse(result["all_passed"])

    def test_each_parameter_and_case_requires_executed_result(self):
        self.report["rows"][0]["idx"] = "1"
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])
        scenarios = self.context["cases"][0]["scenarios"]
        scenarios[0]["parameter"] = "1"
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])
        self.report["rows"][0]["display"] = "CASE1"
        self.assertTrue(task.verify_run(self.context, self.report)["evidence_consistent"])
        scenarios.append({"case": "CASE2", "module": self.mod, "selector": "demo.Cases#one", "parameter": "2"})
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])
        self.report["rows"].append({**self.report["rows"][0], "idx": "2", "display": "CASE2"})
        self.assertTrue(task.verify_run(self.context, self.report)["evidence_consistent"])
        scenarios[0]["selector"] = "demo.Cases"
        self.assertFalse(task.verify_run(self.context, self.report)["evidence_consistent"])

    def test_task_cli_accepts_current_run_and_rejects_stale_or_malformed_report(self):
        self.dest.write_text(json.dumps(self.context))
        report_file = self.base / "report.json"
        report_file.write_text(json.dumps(self.report))
        cmd = [sys.executable, "-I", task.__file__, "verify-run", str(self.dest), str(report_file)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["all_passed"])
        self.source.write_text(self.source.read_text() + "// changed after run\n")
        result = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["evidence_consistent"])
        report_file.write_text("[]")
        result = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("error", json.loads(result.stderr))


if __name__ == "__main__":
    unittest.main()
