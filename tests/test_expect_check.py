"""expect_check: CASE coverage and stated order against expected results. Local text only."""
import unittest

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


if __name__ == "__main__":
    unittest.main()
