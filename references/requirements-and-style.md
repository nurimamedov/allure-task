# Requirements, style and fixtures

## Sources

Maintain citations in the task file; full sanitized artifacts stay beside it. Each assertion must have an expectation source, not just a link to a document.

| Source | Selection and required evidence |
| --- | --- |
| Functional spec | Highest applicable product version not above the target. Save page ID, product version, page revision, section, URL, the exact sentence each assertion relies on, and the selection reason. If lower than the target, say why. |
| Business requirement | Follow the spec's «used in scenarios» links and change history first. Read the linked scenario, prerequisites, boundaries and component requirements. An unversioned requirement needs applicability from its requirement/stage/delivery history; its revision number is not a release version. |
| API contract | The contract repository at the release branch of the target version; full commit SHA, path/operation, line range and relevant `$ref`/errors. A search finds an excerpt, not the whole contract: read the exact source by SHA. |
| Allure | Case ID, selected CASE/parameters, preconditions, full expected results, source links and needed attachments. For a supplied result URL retain resultId/launchId and compare its scenario snapshot with the current card. |
| Stand | Actual version/commit per needed service, hostname/IP and time; the expected line of each product separately. A mixed runtime needs an explicit compatibility explanation. |
| Jira | Affects/Fix versions, status AND resolution, relevant comments, links to requirements and delivery evidence. Closed does not mean deployed. |

Read wiki pages by table of contents and section, not whole. Preserve strikeouts, tables, expanded content and condition scope. If Markdown makes a rule ambiguous, inspect the original relevant fragment. A revised page may describe a change not deployed to the target.

With the Allure TestOps MCP server, `get_case_bundle(fullScenario=true)` expands scenario text but returns only `preconditionChars`; use `get_test_case` for the precondition. Do not implement from trimmed steps. `get_case_bundle.lastChange.changeId` is the card version to record with the scenario; `get_test_case_changes(testCaseId, size)` lists who edited which fields and when (`scenario` = steps). Read only selected cases, but include their complete prerequisites. Use `triage_launch` for grouped failures, not hundreds of single-result calls. AQL contains is `~=`, lists `[..]`, custom fields `cf["Name"]`.

The functional spec governs the algorithm, the API contract the transport, the business requirement the user path, and Allure the selected checks. When they disagree about the same scenario, report the mismatch to the user before acting on it, with the exact conflicting sentences and their applicability; a spec/contract disagreement is reported the same way. Which statement is current is decided in [bugs-and-merge-requests.md](bugs-and-merge-requests.md): applicability first, then a later change made under a requirement, then rank (business requirement > functional spec > Allure). The same section says who to name for a documentation fix and how to correct an Allure card. Keep independent scenarios moving.

## Before writing

1. Confirm case ownership/mapping using annotations, Git history and MR discussions. One case may map to multiple classes; do not assume a requester used for setup is a test of that requester’s function.
2. Search the target release and open merge requests by function, endpoint, class and DTO. Do not search every old worktree.
3. Read 2–3 accepted neighbors: positive, negative, and relevant DB/AMQP/date lifecycle. Save paths and SHA in `style_examples`.
4. Read existing utilities and callers before changing shared code: requesters, response containers, preparation utilities, typed enums, fixture constants, date utilities, DB request classes, JSON and RabbitMQ helpers.
5. Fill every selected CASE row: preconditions, action, expected result and citation, selector, parameters, needed fixtures, before/after rewrite coverage. Keep excluded CASEs and reasons separately.

## Code

- Match the surrounding class layout, method names, annotation versions, `@AllureLink`, `@DisplayName`, lifecycle and the team's comment language. Do not add narration of obvious steps.
- Use project utilities for creation/changes, typed enums for known domains, the project's fixture constants and date utilities. Do not introduce parallel requesters or raw SQL/HTTP wrappers where the framework already handles them.
- Independent assertions belong in `assertAll`. Prove critical prerequisites before the action: correct state, action code, required characteristics, relevant role, etc.
- Every expected result becomes an assertion of the same strength. Where the CASE fixes a set, assert the exact set (`containsExactly…`, `hasSize`), not `contains`/`anySatisfy`; for an error, the documented code **and** message; for a response, every field the CASE lists, not only the status. A looser assertion needs a contract quote that allows it.
- A rejected or failed request also proves that nothing changed: read back the DB/AMQP state the request would have touched (address, region, activation dates, order products, sent messages) and compare it with the state before the request.
- Compare ids, amounts and flags with their JSON type: assert the node type (`isIntegralNumber`, `isBoolean`), then compare `longValue()`/`booleanValue()`, or use typed DTO fields — never `asText()`/`textValue()` and never a text fallback, so `"123"` and `123` cannot both pass. `asLong()` also converts a string and does not prove the type.
- Order is part of the expectation. If the CASE or spec states an order (sorting, «first … then …», priority), assert it with `containsExactly` in that order; if neither states one, compare without order. Record which in the expectation matrix.
- Error details come from the object that carries them. When one service wraps another service's error, assert the outer code and message as the CASE states them, and the inner service's details only where the CASE names them, from the same response element — not from a separate error picked by index.
- Preconditions must be valid for the card. Do not set up a combination the card itself marks as an error (for example an option product on a subscription type that rejects it); if the scenario seems to need it, report the conflict instead of building around it.
- No new helper functions in test sources: neither inside the test class nor in a new fixture/helper file under `src/test`. Reuse existing Base classes, requesters and utilities; if a shared helper genuinely has to be added or changed, do it in the module that owns it, inspect all callers and preserve validation/error handling. Calibrated by blind replays in which new `*Fixture.kt`/`*TestUser.kt` files replaced existing utilities.
- Typed DTOs for valid requests; accepted `mapOf`/`listOf` patterns for malformed bodies. Preserve missing/null/empty/wrong-type differences.
- If DTO defaults/serialization hide the tested distinction, inspect the original response JSON using project helpers. `{}` is not equivalent to an object with explicit null fields.
- Preserve every selected scenario/assertion during rewrites. No weakening, changing offerings or skipping failures to make tests green. Identify product/test/fixture/stand failures separately.
- Review only the task's net diff against the target branch. An upstream fixture change pulled by rebase is not automatically your own fixture edit.

## Stand and fixtures

Select from authorized stands. Check actual versions and services, required route/auth, fixture presence/content, configuration and isolation. Do not automatically fall back to a different host after failure.

Inventory required offering/fixture IDs, their JSON/version/source, catalog content, dictionaries, roles, switchers, DB prerequisites and queues. Prefer existing accepted fixtures. If missing, prepare a precise import/change plan; do not silently substitute similar data or run the global loader.

For AMQP use project trap queues and correlation; do not consume/purge production working queues. Save and restore only affected settings and verify readback. Explicitly scope concurrency: a JVM's `@Isolated` does not block another process on the same mock.

Use the existing targeted runner with explicit worktree and local mode while editing. Match the project timezone, independent of the desktop timezone. Select affected callers when a shared requester/model/helper changes. Compiler success is not test execution.

Keep current source fingerprint, exact selectors/parameter cases, report and cleanup results. Fresh source changes/rebase invalidate old verification. Recheck stand identity when installation or DNS changes during a run.

## Evidence for each assertion

Match expected terms within the selected method and parameter row. Check the wire value behind a typed Kotlin enum, including imports and aliases. Text in a neighboring test cannot establish coverage. If a conflict permits multiple outcomes, list the permitted tuples of status, code, message and source together. Checking each field against an independent list can accept a forbidden combination.

Change one field at a time in a counterexample. Distinguish missing fields, explicit nulls, empty arrays, extra members and wrong JSON types. Check a reported parameter path against the actual request, including array indices. A historical example can support a regression check. A contract claim needs a versioned rule.

When an implementation may be missing, trace the input to the decision or downstream call in the target product branch. Check defaults and fixed arguments. Cite the commit and lines. State whether the deployed service matches that commit only when authorized runtime evidence exists.
