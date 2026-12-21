# Bugs, Allure cards and merge requests

Uppercase words in templates (VERSION, FUNCTION_CODE, SHA, FILE, ID) are placeholders; replace them with real values.

## Check the requirement chain before filing

A failed test proves only that the product and the test disagree. Before a bug is drafted, check that the three layers describing the failing scenario agree:

1. Business requirement: the user scenario and the requirement it implements.
2. Functional spec of the function (the algorithm), with the API contract as its transport.
3. Allure CASE: preconditions, steps and expected result.

When the layers disagree, decide which statement is current, in this order:

1. **Applicability.** Drop every statement that does not apply to the target version: a page revision or a CASE written for a later release, a business scenario for another stage. Many mismatches end here.
2. **Authorized change.** For each remaining statement find what authorizes it: the requirement named in the spec's change history, the revision comment, the linked issue. A lower layer changed later under a requirement that covers exactly this behaviour is current, and the higher layer is stale. A later edit without a stated requirement proves nothing: edits introduce errors too. For the Allure layer, the date and author of a CASE edit come from `get_test_case_changes`; `lastModifiedDate` misses step-only edits.
3. **Rank.** If neither statement has such backing, the higher layer wins: business requirement > functional spec > Allure.
4. **Unresolved.** If the backing requirements contradict each other, or a requirement's scope is unclear, the analyst who last edited the higher layer decides.

What the product does, and since which version, supports a reading but never settles it. The result is a verdict for the user, not an action:

- Report every mismatch first, before filing a bug or changing a test, card or document: which layers disagree, the exact sentences with links, the verdict and the rule behind it. Continue with scenarios the mismatch does not touch.
- The product contradicts the current statement: product bug. Cite the current statement and name the stale one if there is one.
- A document is stale or contradicts itself: the documentation needs a fix, not a product bug. Name who wrote the sentence and who edited the page last, then check the same statement everywhere else it is described (other sections, the contract, neighbouring functions, earlier and later revisions) and list every place that disagrees.
- The Allure CASE is stale: the card needs a fix. Name who edited the scenario last and when, and show the proposed text as a preview before editing.
- Unresolved: draft the question to the analyst with both statements quoted. Until it is answered, do not file a product bug.

Record the check in the task file (`jira`): sources compared, mismatches, the deciding rule, the user's decision.

## Find analogs before filing

1. Read issues linked from Allure, the spec and its history, merge requests and confirmed CASE → bug mappings.
2. Search across projects, not only the one under test: function code, endpoint or routing key, error code, distinctive field, state/action and business symptom. Use separate narrow queries.
3. Include resolved and closed issues and earlier versions; follow relevant links into other projects.
4. Page through useful results and record query, totals and access scope. A failed or partial search cannot support «no analogs».
5. Compare prerequisites, route, request, expected/actual result and version. Similar error text alone does not establish a duplicate.

When a defect drops or truncates items (a limit, a lost identifier, missing records), also search for its downstream symptom in the consuming functions and link those issues: one truncation bug can surface as a server error in another team's function the same day.

## Summary

`[VERSION][FUNCTION_CODE] what the product does wrong, under which condition`

- VERSION is the version of the product that contains the defect; FUNCTION_CODE is the function through which it shows. File the bug in the project of the component that contains the defect, not of the function under test.
- The rest is one plain sentence about observable behaviour that a reader outside the team understands without opening the issue.
- A CASE title names a scenario, not a defect. Test and method names, exception classes and stand names go into the description.

## Reproducible description

The description opens with one sentence that states the defect. It includes:

- Host, service versions/commit, test branch and source snapshot, class/method, Allure case and result.
- Recoverable preparation: fixture with its source, role, state and configuration, not IDs left over from one run.
- Numbered actions with method, route and essential request bodies; any database setup and whether the ordinary API path reproduces it.
- **Expected result with the documentation quote, its location and a link**: for a wiki page, the version, page revision, section and exact sentence, ideally as a text-fragment link (`#:~:text=START,END`); for a contract or code, a permalink pinned to a commit with a line range.
- Actual response/message/database difference and the first causal assertion or log line.

If no documentation supports the expected result, do not file the bug; say what is missing.

## Allure cards and results

Editing a card or a result is an external write: permission first, preview, readback after. Preserve assignees and unrelated fields.

Right before the edit, compare the card's newest `changeId` with the one recorded when the scenario was read. If it differs, reread and rebuild the preview: writing a scenario saved earlier would erase someone else's edit.

Before editing, read two or three neighbouring cards of the same function and match their layout. Never renumber or reuse CASE numbers, since bugs and result comments refer to them: add new CASEs at the end and strike an obsolete one through instead of deleting it. A launch keeps a snapshot of the card, so existing launches still show the old text.

Result comments carry the bug key and at most one short line (date, stand, versions, failed CASEs). Run narration stays in the local task file.

## Merge request

- Title: `[FUNCTION_CODE] exact function name`, taken from the spec, not from a class name.
- Description: what changed and why, links to every in-scope Allure case and issue, material fixture or known-bug limits, and verification as a CI build link and test results.
- For every expected behaviour the change adds or alters that the spec defines, quote the spec: exact sentence, version, revision, section and link.
- Before publishing: correct branches, the final net diff and case scope, no duplicate shared requester, no task files or local notes, current verification or plainly stated missing verification.

Read back title, body, target and SHA after creation. The user merges.

## Review scope

State which CASEs, assertions and fixtures the evidence covers. Keep current card changes separate from saved launch results. Identify any unresolved requirement conflict, missing access or incomplete execution. If the review excluded stands, say so and omit runtime claims. Record independent QA findings separately. Do not publish raw attachments, local task files or the journal.
