"""review_lint: blocking rules and their calibrated exceptions on synthetic diffs."""
import unittest

from helpers import load

lint = load("review_lint", "scripts/review_lint.py")

TEST = "service-a/integration-tests/src/test/kotlin/x/FooTest.kt"


def gitlab_dump(path, lines, new=True):
    head = "@@ -0,0 +1,%d @@" % len(lines) if new else "@@ -10,3 +10,%d @@" % len(lines)
    return "\n".join([f"### {path}", head] + lines) + "\n"


def rules(text):
    return sorted((x["rule"], x["severity"]) for x in lint.lint(lint.parse_diff(text)))


class ReviewLintTest(unittest.TestCase):
    def test_helper_fun_blocks_but_test_and_provider_funs_pass(self):
        diff = gitlab_dump(TEST, [
            "+@AllureLink(\"1\")", "+@DisplayName(\"Класс\")", "+class FooTest {",
            "+    @ParameterizedTest", "+    @CsvSource(\"1 | a\")", "+    @DisplayName(\"CASE {0}\")",
            "+    fun case(n: Int) {", "+    }",
            "+    @JvmStatic", "+    fun data() = listOf(1)",
            "+    private fun helper(x: Int) = x", "+}",
        ])
        found = rules(diff)
        self.assertIn(("R1-helper", "block"), found)
        self.assertEqual(sum(1 for r in found if r[0] == "R1-helper"), 1)

    def test_new_class_without_allure_link_blocks(self):
        diff = gitlab_dump(TEST, ["+@DisplayName(\"x\")", "+class FooTest {", "+}"])
        self.assertIn(("R2-annotations", "block"), rules(diff))

    def test_existing_file_edit_does_not_require_class_annotations(self):
        diff = gitlab_dump(TEST, ["+        val a = 1"], new=False)
        self.assertNotIn("R2-annotations", [r[0] for r in rules(diff)])

    def test_raw_sql_in_test_blocks_but_not_in_db_request_class(self):
        sql = ['+    val q = "SELECT id FROM orders WHERE x = 1"']
        self.assertIn(("R3-sql", "block"), rules(gitlab_dump(TEST, sql, new=False)))
        db = "service-a/integration-tests/common/src/main/kotlin/db/OrdersRequest.kt"
        self.assertNotIn("R3-sql", [r[0] for r in rules(gitlab_dump(db, sql, new=False))])

    def test_local_task_files_block(self):
        diff = gitlab_dump("TASK.json", ["+{}"]) + gitlab_dump("docs/SPEC.md", ["+x"])
        self.assertEqual([r for r in rules(diff) if r[1] == "block"], [("R10-local", "block")] * 2)

    def test_comment_rules_skip_urls_and_bug_links(self):
        diff = gitlab_dump(TEST, [
            "+    // see https://allure.example.com/project/7/test-cases/1 for details",
            "+    // val x = call(a); PROJ-9358",
            "+    // val y = call(b);",
        ], new=False)
        self.assertEqual(rules(diff), [("T2-commented-code", "warn")])
        english = gitlab_dump(TEST, ["+    // check the order status"], new=False)
        self.assertEqual(rules(english), [("R8-comment-lang", "warn")])
        russian = gitlab_dump(TEST, ["+    // проверяем статус заказа"], new=False)
        self.assertEqual(rules(russian), [])

    def test_unified_git_diff_is_parsed_too(self):
        diff = ("diff --git a/x/FooTest.kt b/x/FooTest.kt\nnew file mode 100644\n--- /dev/null\n"
                "+++ b/src/test/kotlin/FooTest.kt\n@@ -0,0 +1,2 @@\n+class FooTest {\n+}\n")
        files = lint.parse_diff(diff)
        self.assertEqual(files[0]["path"], "src/test/kotlin/FooTest.kt")
        self.assertTrue(files[0]["new_file"])

    def test_loose_collection_checks_are_hints(self):
        diff = gitlab_dump(TEST, ["+        assertThat(slices).anySatisfy { it.id == 1 }"], new=False)
        self.assertEqual(rules(diff), [("T4-contains", "hint")])

    def test_astext_on_id_warns(self):
        diff = gitlab_dump(TEST, ['+        assertThat(body.path("orderProductId").asText()).isEqualTo(id.toString())'], new=False)
        self.assertIn(("T5-astext-id", "block"), rules(diff))
        plain = gitlab_dump(TEST, ['+        assertThat(body.path("status").asText()).isEqualTo("ACTIVE")'], new=False)
        self.assertNotIn("T5-astext-id", [r[0] for r in rules(plain)])

    def test_id_text_fallback_blocks(self):
        diff = gitlab_dump(TEST, ['+        assertThat(id.takeIf { it.isIntegralNumber }?.bigIntegerValue()?.toString() ?: id.textValue())'], new=False)
        self.assertIn(("T5-id-text-fallback", "block"), rules(diff))

    def test_weakened_assertions_warn(self):
        diff = ("### " + TEST + "\n@@ -1,3 +1,1 @@\n-        assertThat(a).isEqualTo(1)\n"
                "-        assertThat(b).isEqualTo(2)\n+        assertThat(a).isNotNull()\n")
        self.assertIn(("R7-weaker", "warn"), rules(diff))


if __name__ == "__main__":
    unittest.main()
