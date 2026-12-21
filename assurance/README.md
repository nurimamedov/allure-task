# Review saved HTTP evidence

Keep the journal and original run directory in a private location. The commands
read local files. They cannot authorize a run, prove the effective role of a
user or identify a faulty service from a response alone.

1. Complete `check-sources`. Pin the card URL, precondition and changeId, the
   specification revision, the API ref and commit, and the relevant quotes.
2. Set `stand.host` and `stand.expected_services`. Each service needs its
   version and commit. The product prefix must match the task target.
3. Put `review` at the task root and `calls` on the selected scenario.
   The sample uses synthetic data. See [the fixture](../tests/test_run_review.py)
   for the source and report fields.

```json
{
  "review": {
    "mode": "prospective", "service": "billing/catalog", "probability": 0.7,
    "causes": ["setup", "product"],
    "checks": [{"id": "check roles", "cost": 1,
      "outcomes": {"setup": "unexpected role", "product": "requested roles configured"}}]
  },
  "calls": [{
    "id": "7/1/edit", "route_basis": "Gateway selected by test configuration",
    "contrary": "EDIT is restricted or the product ID differs",
    "role_scope": "setup", "role_path": "/variants",
    "expected": {
      "method": "POST", "origin": "http://mock.example:16180", "path": "/bulk",
      "role_origin": "http://mock.example:47555", "http": 200,
      "/request/actions": ["EDIT"], "/response/items/0/access": "ALLOWED",
      "/response/items/0/reason": null
    },
    "sizes": {"/request/ids": 1, "/response/items": 1},
    "same": {"/response/items/0/id": "/request/ids/0"}
  }]
}
```

Use the exact origin and path. For repeated calls, select the one-based
`occurrence` after method and path filtering. Bind setup IDs to captured
values. Check missing fields separately from explicit nulls. A gateway
request covers only that route. Check query parameters independently.

```sh
python3 -I scripts/task.py review-plan TASK.json --database JOURNAL.sqlite --key check-1
python3 -I scripts/task.py review-run TASK.json RUN/report.json --database JOURNAL.sqlite --key check-1
```

For prospective checks, freeze the plan before an authorized run. Keep
timestamps, stable source and host IPs, the selector plan, service versions
before and after the run, configuration restoration and original Surefire
and Allure files. Use `retrospective` for existing evidence. A changed
source, role, selection or expectation requires a new plan. An unknown
outcome leaves the claim unresolved. Inspect the archived test statuses
separately with `python3 -I assurance/replay.py RUN/report.json`.
