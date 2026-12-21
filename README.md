# allure-task

An agent skill for writing and fixing automated API tests that are linked to [Allure TestOps](https://qameta.io/) cases. It works in Claude Code and Codex, and the scripts run on their own.

In blind replays of five past merge requests, an agent working without the skill missed expected results in all five. It used `contains` where it needed an exact set, skipped an error message and left a rejected request unchecked for side effects. The skill records these gaps before review.

## What it does

- **Traces every expected result to a requirement.** Each selected CASE gets its versioned sources (functional spec revision, API contract at a commit, business requirement) and an expectation matrix: expected result → assertion `file:line` → `exact | partial | missing`.
- **Resolves requirement conflicts by rule, not by the product's current behaviour**: applicability to the target version, then a later change made under a requirement, then rank (business requirement > functional spec > Allure card).
- **Pins evidence to source.** A task file records the repository HEAD and a byte-level fingerprint of the worktree, including edits hidden from `git diff` by index flags or clean filters. A test report proves nothing once the source changed.
- **Checks the diff against review rules.** `review_lint.py` encodes rules calibrated on 90 review remarks from 36 merge requests: raw SQL/HTTP in tests, ids compared as text (`"123"` and `123` both pass), loose collection checks, new helper functions in test sources.
- **Treats the Allure card as versioned data.** The card version is the `changeId` of its newest edit, because `lastModifiedDate` does not move on step-only edits.

## Scripts

All scripts use only the Python standard library (3.10+).

| Script | Purpose |
| --- | --- |
| `scripts/task.py init` | Create a local task file: source snapshot, target versions, existing `@AllureLink` selectors |
| `scripts/task.py check-sources` | Before the first edit: every CASE has an expected result and a versioned requirement |
| `scripts/task.py verify-run` | After a run: the report belongs to the current source and covers every selected scenario |
| `scripts/task.py review-plan` and `review-run` | Freeze a scoped HTTP review and compare it with archived results in a local SQLite journal |
| `scripts/task.py assess` and `compare-projections` | Evaluate a recorded decision or compare keyed collections against source-backed expectations |
| `scripts/task.py parameter-path` and `kotlin-contract` | Locate a value in a request or generate structural Kotlin checks for a selected OpenAPI response |
| `scripts/expect_check.py` | Blocks when a selected CASE has no test or lacks its distinctive expected terms (Russian and English cards) |
| `scripts/review_lint.py` | Deterministic pre-review lint of a test diff |
| `scripts/card_version.py` | Newest edit of an Allure card and the fields it changed |

Environment: `ALLURE_URL` and `ALLURE_PROJECT_ID` for card links in task files; `ALLURE_TESTOPS_URL`, `ALLURE_TOKEN` and optional `ALLURE_API_PREFIX` for `card_version.py` (or a KEY=VALUE file named by `ALLURE_ENV_FILE`).

## Install

Copy or link the folder into your agent's skills directory, for example `~/.claude/skills/allure-task` for Claude Code or `~/.codex/skills/allure-task` for Codex. The skill can use the [Allure TestOps MCP server](https://github.com/nurimamedov/allure-testops-mcp), which provides `get_case_bundle`, `get_test_case_changes` and `triage_launch`.

See the [task format and stand restrictions](references/task-file.md),
[HTTP review](assurance/README.md) and [assertion review](references/reviewer-checks.md).
Keep the scripts and assurance directory together. All three workflows run locally
on saved inputs. No command grants permission to run tests or publish evidence.

## Tests

```sh
python3 -m unittest discover -s tests
```

## License

MIT
