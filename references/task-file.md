# Local task file

`scripts/task.py` is local-only. It has no network client and never starts tests or publishes anything.

Run `init --help`, then initialize with an actual worktree, known case IDs, target product versions and output JSON. With `ALLURE_URL` and `ALLURE_PROJECT_ID` set, each case gets a link to its card. A launch/result URL must first be resolved to its case ID by Allure. `init` keeps every discovered selector; zero matches means “new/unresolved mapping”, not a missing remote case.

The output must be outside the product repository or inside a Git-ignored directory. An existing file is never overwritten. The source snapshot hashes HEAD and actual bytes of tracked and nonignored untracked files, including edits hidden by Git index flags/filters. Raw diffs/config values are not saved. Generated build outputs should remain ignored by the repository. Hidden index flags conservatively mark `dirty=true`. Symlink targets outside the checkout and ignored inputs require separate evidence; submodules/non-regular source entries are rejected.

Fill this one file as evidence arrives:

| Field | Contents |
| --- | --- |
| `function` | `code`, exact `name` |
| `target` | Explicit version per product under test (`--target NAME=VERSION`); an absent product means not yet specified, not assumed equal |
| `sources` | Stable local ID, kind, URL, product version/ref, revision/SHA, relevant section/expectation with the exact sentence quoted (and the line range for YAML/code), checked time; for an Allure card the `changeId` of its newest edit (`get_test_case_changes`) as the revision; unavailable/inapplicable with reason |
| `style_examples` | Accepted test paths, branch/SHA, why they are relevant |
| `cases[].scenarios` | Every selected CASE/parameter variant: `case`, `module`, full `selector` (FQN#method), positive `parameter` index for parameterized tests as recorded in runner row `idx`, expected result, source IDs, fixture needs |
| `excluded` | Explicitly excluded scenarios and the user's reason |
| `stand` | `host`, observed/expected versions, checked time, fixture/config/isolation evidence and unresolved limits |
| `runs` | Report paths, source fingerprint, exact scope/results and cleanup evidence; do not overwrite older evidence |
| `jira` | Requirement-chain check (business requirement / functional spec / Allure) with mismatches and the user's decision; searches/coverage, compared candidates, and field values with source/user decision |
| `mr` | Title, description, source/target branch, existing MR URL if any |
| `authorization` | Actual user-granted actions and scope; an empty field never grants permission |

Use `snapshot --repo ACTUAL_PATH` when a current source identity is needed. This prints hashes, not source or credentials.

After a run use:

```text
python3 -I scripts/task.py verify-run TASK_JSON REPORT_JSON
```

The command compares the test runner's before/after source snapshots to the current worktree, checks the selected host and runner verdict, and verifies every recorded scenario has an executed result in its module. Parameterized methods require `parameter`, even if only one result is available. Null is not a parameter index. A class-only selector cannot prove individual CASE coverage. Skipped results do not count as executed.

Invalid/ambiguous artifacts and unknown statuses cannot prove execution. Every row must reference existing saved evidence files; deleting the list does not bypass this check. Keep the original run directory when archiving a report, since its paths refer there. Duplicate row identities are rejected. Repeated results retain every evidence file and the worst status; inspect retries or missing parameter identity before rerunning. Module ownership is part of identity: the same FQN/method in two modules is independent. The runner also checks every requested selector so a passing method cannot hide a second method that produced no result.

The byte-based fingerprint supersedes the initial diff-based fingerprint. Old reports must be rerun; do not relabel their hashes to make them current.

Output includes `evidence_consistent`, `all_passed`, counts and problems. Exit 0 means source/scope consistency only; known failed tests still appear as failed. Exit 1 means stale/incomplete evidence; exit 2 means invalid input/tool failure. The command does not prove expectations, fixture correctness, cleanup, product classification, Jira routing or publication readiness. Those are the skill's evidence checks.

## Report format

`verify-run` reads a JSON report written by your test runner:

```json
{
  "meta": {"host": "stand.example.test", "source": {"repository": "…", "head": "…", "fingerprint": "…"},
           "source_after": {"…": "same snapshot taken after the run"}, "exit_code": 0},
  "rows": [{"module": "service-a/integration-tests", "cls": "demo.Cases", "name": "one", "idx": null,
            "status": "passed", "evidence": ["/path/to/TEST-demo.Cases.xml"]}]
}
```

Take both snapshots with `scripts/task.py snapshot --repo WORKTREE` (or `source_snapshot.snapshot`) immediately before and after the run.

## Scope and result identity

```sh
python3 -I scripts/task.py init --repo WORKTREE --case 123456 --target billing=2.4.0 --target-branch release/2.4 --stand-mode none --out TASK.json
```

Use a path outside the checkout. The branch check reads `origin/release/2.4` locally. A missing ref stops initialization and prints a scoped fetch command. The tool never fetches on its own.

- `stand.mode=none` excludes discovery, host selection, probes and runs. Leave the host empty. Review source and saved documents only.
- `real-only` requires a host, `kind: "real"` and a nonempty `kind_evidence` describing its identity. Stop if it might be a mock.
- `any-authorized` is the default for old tasks. Check the user's authorization separately in every mode.

Record Allure IDs in each row's `links` array as strings or card URLs. If links are absent, verification looks for a matching literal annotation in the checkout. A conflicting link blocks the match. A parameterized row needs a positive index and a display name identifying the CASE. Use `result_display` to pin an exact label. Two cards sharing one execution need matching `shared_result` values and separate identity evidence. A second scenario on the same card needs its own result.

When checking runtime versions, record `stand.expected_services` by PRODUCT/SERVICE and keep before and after evidence. The [HTTP journal](../assurance/README.md) also requires the original artifacts, request bindings and restoration evidence.
