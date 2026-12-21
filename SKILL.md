---
name: allure-task
description: 'Write, rewrite or fix automated API tests that are linked to Allure TestOps cases. Use before any test authoring, including test changes found during a bug fix or a merge request review, even without an Allure link. Traces every expected result from versioned requirements to an assertion, reuses the team''s framework and style, verifies the run against the exact source snapshot, and prepares bug reports and merge requests with evidence. Pure reruns and stand checks do not need it.'
---

# Allure task

Load before writing or changing automated tests, including work discovered during a bug fix or merge request review. Keep using it for the whole task; a follow-up message does not reset accepted scope, sources or permissions.

Terms: a **case** is an Allure TestOps card with a numeric ID; a **CASE** is one numbered scenario inside a card. Requirement layers, from highest to lowest: the **business requirement**, the **functional spec** of the function (the algorithm) with its **API contract** (OpenAPI/YAML, the transport), and the **Allure CASE** (the selected checks).

## Start with context, not code

1. Resolve the actual repository/worktree, target branch and function. A launch tree URL contains a **result ID**, not necessarily a case ID: resolve it through Allure first. Find existing `@AllureLink` annotations, classes and open merge requests before creating a replacement. «No test exists» is a conclusion only with the refs and file extensions searched (`.kt` and `.java`, target and previous release branches, open merge requests).
2. Derive the target version of every product under test separately. Honor explicit version ceilings, excluded CASEs, branch names and allowed stands. Ask only for information that cannot be recovered and changes the decision; continue independent preparation meanwhile.
3. Create or reuse one local task file outside the product repository or in an ignored directory:
   ```bash
   python3 -I scripts/task.py init --repo WORKTREE --case 123456 --target billing=2.4.0 --out ~/tasks/billing-123456.json
   ```
   The command is local-only: it records the source identity and finds existing selectors from `@AllureLink`. It never overwrites a task. See [task-file.md](references/task-file.md).

If the user excludes stands, set `--stand-mode none` and skip discovery, probes and execution. For real environments only, use `--stand-mode real-only` and record how you ruled out mocks. Preserve these limits across follow-ups. Use `--target-branch BRANCH` to check a local tracking ref before editing. Keep review-only work read-only.

Do not restart research on every turn. Reuse unchanged sources by page revision, Git SHA and card version; refresh live stand state only for an authorized run within the saved scope.

The version of an Allure card is the `changeId` of its newest edit, not `lastModifiedDate`, which does not move on step-only edits. Record the `changeId` with the scenario you read, and reread the scenario only when it differs. Check it before implementation, before the verification run, and before filing a bug or editing the card: `get_test_case_changes` in the [Allure TestOps MCP server](https://github.com/nurimamedov/allure-testops-mcp), or `python3 -I scripts/card_version.py CASE_ID [KNOWN_CHANGE_ID]` (exit 1 = changed). When the card changed, report who changed which fields and when, then update the affected CASEs.

## Requirements and implementation

Read [requirements-and-style.md](references/requirements-and-style.md) before test edits.

- Read the applicable version of the functional spec (highest version not above the target), its API contract at a pinned commit, and the business requirement it implements. Use section-level reads, narrow issue fields and compact Allure results.
- A case summary is discovery, not an authoring input: read the full selected steps, expected results and precondition before implementation. Separate the current card, the launch snapshot and a rerun. Never infer pass/fail from an empty status, an access error or the Automated layer.
- Build the CASE → prerequisite → assertion → source → selector → fixture map. Before the first test edit, run `scripts/task.py check-sources TASK.json`: every selected CASE needs its expected result, versioned sources and at least one requirement beyond the Allure card (or `requirement_check` with the reason); every recorded conflict needs a verdict and basis.
- Select 2–3 accepted neighboring tests from the target release; reuse their framework and style. Do not add helper functions to test sources, replace enums with strings, invent fixture IDs, or weaken assertions to get green.

## Stand and execution

- Choose an authorized stand by the actual versions of the services you need, routes, roles, fixture content and isolation. A hostname is not version evidence.
- Identify changes to shared state (configuration store, database, message broker, catalog) before running. Save and restore settings with the project's own mechanisms and read them back. A JVM-level `@Isolated` does not reserve a shared stand across processes.
- Run only the selected tests from the local worktree; do not publish a branch to verify it. Record selectors, the exact source snapshot, stand observations and the report path in the task.
- Read Surefire and Allure results, not the build tool's exit code. Classify each failure with its causal line: product | test | fixture | stand | infra | CI-config.
- Run `scripts/task.py verify-run TASK.json REPORT.json`. It checks that the report belongs to the current source and covers every selected scenario. Consistency is not a green run and not proof of a product bug.

## Bugs, Allure cards and merge requests

Read [bugs-and-merge-requests.md](references/bugs-and-merge-requests.md) when a bug, a card edit or a merge request is part of the task.

Before a bug is drafted, check that the business requirement, the functional spec and the Allure CASE agree. Report a mismatch to the user first. Which statement is current is decided in this order: applicability to the target version, then a later change made under a requirement, then rank (business requirement > functional spec > Allure); if that does not settle it, the analyst decides and no product bug is filed meanwhile.

Prepare all reviewable content before asking for publication permission. Test authoring itself does not authorize issue tracker, Allure, Git hosting or CI writes. Agents never merge.

## Before completion

- Check the final diff against the selected CASEs and the style examples; include affected callers when shared code changed.
- Build the expectation matrix in the task file: for every selected CASE, each expected result (quoted from the card or spec) → the assertion that proves it (`file:line`) → strength `exact | partial | missing`. Exact means the same set, the stated order, the JSON type and the error source. Fix every `partial`/`missing` or record a deliberate exclusion with its reason. Assert the error message, not only the code, and read back «nothing changed» for rejected requests. In blind replays of five past merge requests, every one lost assertions without this step.
- `scripts/expect_check.py --task TASK.json --repo WORKTREE --base origin/TARGET` blocks when a selected CASE has no test, parameter row or its distinctive expected terms.
- `scripts/review_lint.py --repo WORKTREE --base origin/TARGET`, then the reviewer pass in [reviewer-checks.md](references/reviewer-checks.md): fix every `block`, answer each `warn` with a fix or a one-sentence reason.
- For each assertion, record what the fixture can actually expose. Pair a passing control with a rejected counterexample on the reviewed commit. Run the [final matrix check](references/reviewer-checks.md#final-assertion-review). If independent QA was requested, retain its separate verdict and scope.
- For an HTTP claim, use the [local review journal](assurance/README.md) to bind the expected fields to the original request and response.
- Check that the evidence belongs to the final source snapshot and the selected scenarios. Disclose partial execution and remaining product defects.
- Keep task files, evidence and local notes out of product commits.

Finish with the changed behavior, concrete verification, links and remaining limits.

When reviewing an expanded assertion, name a concrete invalid payload that the change would newly accept. If the contract allows a missing field or `[]`, accepting both is consistent; accepting `null`, a string instead of an array, or an extra item needs separate contractual support.
