"""expect_check: CASE coverage and stated order against expected results. Local text only."""
import unittest
import tempfile
from pathlib import Path

from helpers import load

ec = load("expect_check", "scripts/expect_check.py")

TASK_MD = """# Function

## Allure 1035564

### [1.18.0] CASE 17. Дата позже максимума

**Ожидаемый результат:**

422
{ "errorCode": "DateToAfterMax", "userMessage": "..." }

**Источник:** Allure 1035564, CASE 17.

### [1.18.0] CASE 18. ProductOfferingUnavailable (конфликт из каталога)

**Ожидаемый результат:**

422
{ "errorCode": "ProductOfferingUnavailable", "userMessage": "{apcConflictMessage}" }
Ошибка каталога пробрасывается без изменений (serviceName/errorCode/userMessage).

**Источник:** Allure 1035564, CASE 18.

### CASE 3. Сортировка

**Ожидаемый результат:** сначала INQUIRY, затем TECHORDER:
[ {"eventSourceType": "INQUIRY"}, {"eventSourceType": "TECHORDER"} ]

### CASE 6. Дата в формате YYYY-MM-DDTHH:MM:SS
**Ожидаемый результат:** поле dateTo в формате YYYY-MM-DDTHH:MM:SS
"""


def run(code):
    return {(f["rule"], f["case"]) for f in ec.check(ec.cases_from_md(TASK_MD), {"T.kt": code})}


class ExpectCheckTest(unittest.TestCase):
    def test_parses_cases_and_expected_sections(self):
        cases = ec.cases_from_md(TASK_MD)
        self.assertEqual([c["case"] for c in cases], ["17", "18", "3", "6"])
        self.assertIn("ProductOfferingUnavailable", cases[1]["expected"])
        self.assertNotIn("Источник", cases[0]["expected"])

    def test_missing_case_blocks_present_case_does_not(self):
        code = 'errorCode = "DateToAfterMax"\n assertThat(x).containsExactly(INQUIRY, TECHORDER)\n dateTo'
        found = run(code)
        self.assertIn(("E1-case-missing", "18"), found)
        self.assertNotIn(("E1-case-missing", "17"), found)

    def test_case_number_in_display_name_counts_as_present(self):
        code = '@DisplayName("CASE 18. ProductOffering conflict")\n DateToAfterMax INQUIRY TECHORDER containsExactly'
        self.assertNotIn(("E1-case-missing", "18"), run(code))

    def test_stated_order_requires_ordered_assertion(self):
        loose = 'DateToAfterMax ProductOfferingUnavailable assertThat(s).containsExactlyInAnyOrder(TECHORDER, INQUIRY)'
        self.assertIn(("E3-order", "3"), run(loose))
        exact = 'DateToAfterMax ProductOfferingUnavailable assertThat(s).containsExactly(INQUIRY, TECHORDER)'
        self.assertNotIn(("E3-order", "3"), run(exact))

    def test_array_order_without_order_words_is_not_a_requirement(self):
        md = '### CASE 2. Действия\n**Ожидаемый результат:** [ {"action": "VIEW"}, {"action": "ADD_OPTION"} ]\n'
        found = ec.check(ec.cases_from_md(md), {"T.kt": "VIEW ADD_OPTION containsExactlyInAnyOrder"})
        self.assertEqual([f for f in found if f["rule"] == "E3-order"], [])

    def test_date_format_is_not_a_term(self):
        self.assertNotIn(("E1-case-missing", "6"), run("DateToAfterMax ProductOfferingUnavailable dateTo"))

    def test_sibling_case_or_other_method_cannot_prove_coverage(self):
        self.assertFalse(ec.case_present("6", 'CASE 6.1'))
        self.assertTrue(ec.case_present("6", 'CASE 6. Description'))
        case = dict(case="6", selector="demo.Sample#validate", expected="IncorrectFormat", module="m")
        files = {"m/src/test/kotlin/demo/Sample.kt": 'class Sample {\n @DisplayName("CASE 6.1")\n fun validate() {}\n @DisplayName("CASE 6")\n fun other() { IncorrectFormat }\n}',
                 "m/src/test/kotlin/demo/Another.kt": 'CASE 6 IncorrectFormat'}
        self.assertEqual(ec.check([case], files)[0]["severity"], "block")
        self.assertEqual(ec.check([dict(case, selector="demo.Sample#other")], files), [])
        self.assertEqual(ec.check([dict(case, module="wrong")], files)[0]["severity"], "block")

    def test_scenario_reference_does_not_hide_real_terms(self):
        self.assertEqual(ec.tokens("same exclusions as CASE8. IncorrectFormat CASE8_ERROR"),
                         {"IncorrectFormat", "CASE8_ERROR"})
        self.assertEqual(ec.tokens('errorCode = CASE8; see CASE9.1; errorCode = "CASE7"'), {"CASE8", "CASE7"})

    def test_conflict_enum_only_selected_provider_row(self):
        source = '''import demo.enums.ConflictCodes
class Sample {
    fun data(): List<Params> = listOf(
        Params(
            testName = "CASE_2. One",
            expected = ConflictCodes.FIRST.value
        ),
        Params(
            testName = "CASE_3. Two",
            expected = ConflictCodes.SECOND.value
        ),
    )
    @MethodSource("data")
    fun validate(params: Params) {}
}
'''
        case = dict(case="2", expected="RealCode", selector="demo.Sample#validate")
        files = {"src/test/kotlin/demo/Sample.kt": source}
        packages = {"demo.enums.ConflictCodes": {"FIRST": "RealCode", "SECOND": "OtherCode"}}
        self.assertEqual(ec.check([case], files, packages), [])
        self.assertEqual(ec.check([dict(case, expected="OtherCode")], files, packages)[0]["rule"], "E2-token-missing")

    def test_conflict_enum_uses_snapshot_and_selected_method(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            ec.git(repo, "init", "-q")
            enum = repo / "ConflictCodes.kt"
            enum.write_text('package demo.enums\nenum class ConflictCodes(val value: String) {\n'
                            '    WRONG_NAME("RealCode"),\n    OTHER("RealCodeExtra");\n}\n')
            ec.git(repo, "add", "ConflictCodes.kt")
            ec.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture")
            enum.write_text(enum.read_text().replace('"RealCode"', '"ChangedCode"'))
            snapshot = ec.conflict_code_values(repo, "HEAD")
            working = ec.conflict_code_values(repo, None)
            source = '''import demo.enums.ConflictCodes
class Sample {
    @DisplayName("CASE 2")
    fun validate() { assertThat(code).isEqualTo(ConflictCodes.WRONG_NAME.value) }
    @DisplayName("CASE 3")
    fun other() { assertThat(code).isEqualTo(ConflictCodes.OTHER.value) }
}
'''
            files = {"src/test/kotlin/demo/Sample.kt": source}
            case = dict(case="2", expected="RealCode", selector="demo.Sample#validate")
            self.assertEqual(ec.check([case], files, snapshot), [])
            self.assertEqual(ec.check([case], files, working)[0]["rule"], "E2-token-missing")
            self.assertEqual(ec.check([dict(case, expected="ChangedCode")], files, working), [])
            self.assertEqual(ec.check([dict(case, expected="RealCodeExtra")], files, snapshot)[0]["rule"], "E2-token-missing")
            self.assertEqual(ec.check([dict(case, selector="demo.Sample#other", case="3")], files, snapshot)[0]["rule"], "E2-token-missing")
            self.assertEqual(ec.check([case], {next(iter(files)): source.replace("demo.enums", "other.enums")}, snapshot)[0]["rule"], "E2-token-missing")

if __name__ == "__main__":
    unittest.main()
