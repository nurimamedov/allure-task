# Reviewer pass before an MR

Source: 90 review remarks in 36 merge requests of a Kotlin API test suite (Feb–Nov 2026), from reviewers of any author's merge request, clustered by recurring theme. Rules already in [requirements-and-style.md](requirements-and-style.md) are not repeated here.

## 1. Run the lint

```bash
python3 -I scripts/review_lint.py --repo WORKTREE --base origin/TARGET_BRANCH
```

`block` must be fixed: new helper `fun` in a test file, raw SQL/HTTP in a test, a new test class without `@AllureLink`/`@DisplayName`, task/SPEC/change-log files in the diff, an id compared through `asText()`. These rules passed on three accepted merge requests; the only blocks on accepted code were helpers written before the rule existed. `warn` and `hint` lines are questions for the read below: fix or be ready to justify in one sentence.

## 2. Read the net diff as the strictest reviewer

Ask each question of the diff, not of the intent. Every rule has a case where applying it blindly is wrong; the counterexample decides.

| Check | Seen in | Do not apply when |
|---|---|---|
| Collection assertions pin the set the CASE fixes: `containsExactly`/`containsExactlyInAnyOrder`, `hasSize`, the concrete conflict code — not `contains`/`containsAll`. | 3 MRs | The spec allows extra elements (extensible list, paging). Then `contains` plus an explicit statement of what may be extra. |
| Order is either asserted (if the spec sorts) or neutralised by sorting/`InAnyOrder` (if it does not). | 2 MRs | Never assert an order the spec does not promise; that is a flaky test. |
| Dates: compare `LocalDateTime` values directly; no round-trip through string converters; take the current time from the database clock helper; no ±1 s windows against the DB clock — use a margin the scenario tolerates. | 4 MRs | The scenario is about the string format or second precision itself. |
| Price/amount checks state the scale the spec defines (e.g. `setScale(2, RoundingMode.HALF_UP)`) before comparing `BigDecimal`. | 1 MR, 13 remarks | The spec defines another precision; rounding would hide a defect. |
| Entity/DTO fields use concrete types (`LocalDateTime`, typed params), composite keys stay `@EmbeddedId`. | 4 MRs | Negative bodies built with `mapOf` (already a rule); a Hibernate mapping that fails with the stricter type — keep it and say why. |
| Assertions carry a short message in the team's language (`.as("…")` / message argument). | 3 MRs | One-line parametrised checks where the message would only repeat the code. |
| No noise: commented-out code, `= null` defaults, stray whitespace, reverted foreign files, empty preconditions. | 9 MRs | A disabled block that documents a known bug with its key (a disabled annotation plus the issue key). |
| Test file and class names stay unless the function changed: a rename loses the Allure history. `Id`, not `ID`. | 3 MRs | Field names that mirror a JSON/DB contract keep the contract spelling. |
| Test-class constants: `private companion object`; values from the shared fixture constants are not copied into it; a value repeated in every call becomes one variable. | 3 MRs | JUnit `@MethodSource` providers that must be visible (`@JvmStatic`). |
| Requesters: path starts with `/`; optional parameters go last. | 1 MR | Changing an existing signature that positional callers rely on. |
| `!!` only where a null must fail the test; otherwise assert presence with a message first. | 1 MR | — |
| Test data and expected values match the Allure card (the exact CASE, offering and conflict type); ask «where does this number come from?» for every literal. | 5 MRs | A confirmed analyst decision that differs from the card: cite it and fix the card through the usual path. |

## 3. Close the loop

- A new recurring remark (seen in ≥2 MRs or from ≥2 reviewers) becomes a row here with its counterexample; a lint rule only after it passes on accepted MRs without false blocks.
- A single-MR remark stays in that MR.

## Final assertion review

Run the ordinary diff check first. For the final committed diff, add one row per assertion to the task's `expectation_matrix`. Use CARD/CASE with an optional [INDEX] suffix or a unique scenario `review_id`. For example, the following row belongs to card 123456.

```json
[{"case":"123456/CASE1","path":"src/test/kotlin/Cases.kt","assertion":"visible","expected":"visible is true","strength":"exact","detection":"proven"}]
```

Use `exact`, `partial` or `missing` for the assertion. Assess detection independently as `proven`, `limited` or `unverified`. Give a `reason` for every gap. A fixture that never contains an extra item cannot establish that the test catches extras. Keep these limits in the review.

Save control and invalid samples in a separate JSON array. Replace SHA with the full commit ID and record the actual trace or run. Never fabricate the two outcomes. The checker validates the records and does not execute Kotlin.

```json
[{"case":"123456/CASE1","path":"src/test/kotlin/Cases.kt","assertion":"visible","sha":"SHA","control":{"visible":true},"invalid":{"visible":false},"control_passed":true,"invalid_passed":false,"evidence":"Static trace at Cases.kt:5"}]
```

```sh
python3 -I scripts/review_lint.py --repo WORKTREE --base origin/TARGET --task TASK.json --counterexamples PAIRS.json
```

Recheck the pairs after a new commit. Keep independent review findings separate from the author's checks. Report which claims were verified by static inspection, local execution or an authorized run.
