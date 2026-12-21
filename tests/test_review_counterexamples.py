"""Offline reviewer records and selected Kotlin provider rows."""
import unittest

from helpers import load

lint = load("review_lint", "scripts/review_lint.py")
ec = load("expect_check", "scripts/expect_check.py")

TEST = "src/test/kotlin/demo/SampleTest.kt"
SOURCE = '''class SampleTest {
    companion object {
        val codes = listOf(
            "billDetails",
            "isEditable"
        )
        val other = listOf("otherCode")
        fun data(): List<Params> = listOf(
            Params(
                testName = "CASE_2. One",
                expected = codes
            ),
            Params(
                testName = "CASE_3. Two",
                expected = other
            ),
        )
    }
    @MethodSource("data")
    @DisplayName("Prices")
    fun check(params: Params) {}
}
'''


class ProviderTest(unittest.TestCase):
    def test_only_bound_row_and_list(self):
        case = dict(case="2", selector="demo.SampleTest#check", expected="billDetails isEditable")
        self.assertEqual(ec.check([case], {TEST: SOURCE}), [])
        for source in (SOURCE.replace('Source("data")', 'Source("other")'),
                       SOURCE.replace("CASE_3", "CASE_2"), SOURCE.replace("CASE_2", "CASE_2.1")):
            self.assertEqual(ec.check([case], {TEST: source})[0]["rule"], "E2-token-missing")
        missing = ec.check([dict(case, expected="otherCode")], {TEST: SOURCE})
        self.assertEqual(missing[0]["rule"], "E2-token-missing")


class CounterexampleTest(unittest.TestCase):
    def pair(self, **changes):
        return dict({"case": "1", "path": TEST, "control": [34, 33], "invalid": [34, 33, 33],
                     "control_passed": True, "invalid_passed": False, "evidence": "SampleTest.kt:22"}, **changes)

    def check(self, *pairs):
        return lint.counterexample_findings([{"path": TEST}], list(pairs))

    def test_conflict_allowlist_calls_for_tuple_review(self):
        def issues(line):
            files = lint.parse_diff(f"### {TEST}\n@@ -1,2 +1,3 @@\n+{line}\n")
            return [r for r in lint.lint(files) if r["rule"] == "R7-conflict-code"]

        allowed = ".allMatch { it in listOf(ConflictCodes.A.value, ConflictCodes.B.value) }"
        self.assertEqual([r["severity"] for r in issues(allowed)], ["warn"])
        self.assertEqual(issues(".allMatch { it == ConflictCodes.A.value }"), [])
        self.assertEqual(issues("// " + allowed), [])
        self.assertEqual(issues(".allMatch { it in listOf(Types.A, Types.B) }"), [])

    def test_type_null_duplicate_and_identity(self):
        self.assertEqual(self.check(self.pair(), self.pair(control=False, invalid="false"),
                                    self.pair(control=False, invalid=0), self.pair(control={}, invalid={"x": None}),
                                    self.pair(control={"row": 41}, invalid={"row": 42})), [])

    def test_false_pass_or_unverified_control_blocks(self):
        for pair in (self.pair(invalid_passed=True), self.pair(control_passed=False),
                     self.pair(invalid_passed=None), self.pair(invalid_passed=0)):
            self.assertEqual(self.check(pair)[0]["severity"], "block")

    def test_invalid_record_cannot_pass(self):
        for pairs in ([], [self.pair(path="other.kt")], [self.pair(evidence="")],
                      [self.pair(control={"a": 1, "b": 2}, invalid={"b": 2, "a": 1})]):
            with self.assertRaises(ValueError):
                self.check(*pairs)


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(case="42/8", path=TEST, assertion="true/hidden", expected="hidden present",
                        strength="exact", detection="proven")
        self.task = dict(cases=[dict(id=42, scenarios=[dict(case="8")])], expectation_matrix=[self.row])
        self.pair = dict(case="42/8", path=TEST, assertion="true/hidden", sha="a" * 40)

    def findings(self, *pairs):
        return lint.matrix_findings(self.task, pairs, "a" * 40)

    def test_each_scenario_variant_and_branch_needs_a_pair(self):
        self.assertEqual(self.findings(self.pair), [])
        self.task["cases"][0]["scenarios"].append(dict(case="9", parameter=2))
        self.task["expectation_matrix"].append(dict(self.row, assertion="false/hidden"))
        rows = self.findings(self.pair)
        self.assertEqual([r["severity"] for r in rows], ["block", "block"])
        self.assertIn("42/9[2]", rows[0]["msg"])
        self.assertIn("false/hidden", rows[1]["msg"])

    def test_limits_do_not_disappear_when_expected_set_is_exact(self):
        self.row.update(detection="limited")
        with self.assertRaises(ValueError):
            self.findings(self.pair)
        self.row.update(reason="RS contains only the hidden field")
        self.assertEqual(self.findings(self.pair)[0]["severity"], "warn")
        self.assertIn("block", [r["severity"] for r in self.findings()])
        for change in [dict(strength="partial"), dict(detection="unverified"), dict(strength="missing")]:
            self.row.update(change)
            self.assertEqual(self.findings(self.pair)[0]["severity"], "block")

    def test_reject_stale_or_unrelated_records(self):
        for change in [dict(sha="b" * 40), dict(assertion="wrong"), dict(case="42/6"), dict(path="Else.kt")]:
            with self.assertRaises(ValueError):
                self.findings(dict(self.pair, **change))
        self.task["expectation_matrix"].append(self.row)
        with self.assertRaises(ValueError):
            self.findings(self.pair)
