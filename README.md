# Prior Authorization API

A backend service for prior authorization: provider offices submit requests for planned
procedures, reviewers approve or deny each procedure, members see the outcome, and operations
admins keep the queue moving. Built for the
[Oxbridge Health engineering challenge](https://github.com/rgavrilov5/prior-auth-api-challenge)
(the original brief is in [docs/challenge.md](docs/challenge.md)).

**Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, pytest. All data is
synthetic.

- [How to run it](#how-to-run-it)
- [A tour of the API](#a-tour-of-the-api)
- [How the code is organised](#how-the-code-is-organised)
- [Decisions and assumptions](#decisions-and-assumptions)
- [What I'd do next](#what-id-do-next)
- [How I used AI](#how-i-used-ai)

## How to run it

### With Docker (quickest)

You need Docker with Compose.

```bash
docker compose up --build
```

This starts PostgreSQL, applies the migrations, loads the seed data and serves the API at
<http://localhost:8000>. Open <http://localhost:8000/docs> for the interactive reference.

To call the API you need an identity token. Tokens are faked locally; mint one for any seeded
user:

```bash
docker compose exec api dev-token --list          # who's who
docker compose exec api dev-token office-maine    # prints a token
```

In `/docs`, click **Authorize** and paste the token. Or use curl (see the tour below).

### Without Docker

You need [uv](https://docs.astral.sh/uv/) and a PostgreSQL 14+ server.

```bash
uv sync                                   # installs Python 3.12 and dependencies if needed
cp .env.example .env                      # then edit DATABASE_URL to point at your database
uv run alembic upgrade head               # create the schema
uv run seed-data                          # load synthetic practices, members and users
uv run uvicorn prior_auth.main:app_from_environment --factory --reload
```

`docker compose up db` gives you a suitable PostgreSQL if you don't have one.

### Running the tests

The tests need a real PostgreSQL database, because several rules are enforced by the database
itself. **The test database is wiped on every run.** The Compose database creates one called
`prior_auth_test` for this:

```bash
docker compose up -d db
uv run pytest                    # uses TEST_DATABASE_URL from .env, or the default below
uv run ruff check . && uv run ruff format --check .
```

The default `TEST_DATABASE_URL` is
`postgresql+psycopg://prior_auth:prior_auth@localhost:5432/prior_auth_test`. CI
(`.github/workflows/ci.yml`) runs the linters and the tests against PostgreSQL 16, and
smoke-tests the Docker Compose stack.

## A tour of the API

The seed data has two practices at opposite ends of the country, so the time zone rules are
easy to try:

| Handle | Role | Notes |
|---|---|---|
| `office-maine` | office | Maple Hollow Family Medicine, Bangor ME (America/New_York) |
| `office-hawaii` | office | Ohana Bay Orthopedics, Honolulu HI (Pacific/Honolulu) |
| `member-maya` | member | Maya Thompson, `OXH100001`: patient of both practices, covered indefinitely |
| `member-daniel` | member | Daniel Kealoha, `OXH100002`: Hawaii patient, covered through 2026-12-31 |
| | | Priya Shah, `OXH100003`: Maine patient whose coverage lapsed at the end of 2025 |
| | | Tom Becker, `OXH100004`: covered, but not a patient of either practice |
| `reviewer-rivera` | reviewer | Alex Rivera, RN |
| `reviewer-okafor` | reviewer | Dr. Sam Okafor, MD, who also **treats Maya**, so never reviews her requests |
| `admin-chen` | admin | Jordan Chen, operations |

```bash
OFFICE=$(docker compose exec -T api dev-token office-maine)
REVIEWER=$(docker compose exec -T api dev-token reviewer-rivera)
MEMBER=$(docker compose exec -T api dev-token member-maya)
ADMIN=$(docker compose exec -T api dev-token admin-chen)

# 1. An office submits a request. (Pick a date of service in the next year.)
curl -s localhost:8000/v1/office/requests -H "Authorization: Bearer $OFFICE" \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"member_number": "OXH100001", "diagnosis_code": "M54.16",
       "date_of_service": "2027-01-15",
       "procedures": [{"code": "72148", "units": 1}, {"code": "97110", "units": 12}],
       "clinical_note": "Radicular pain for 8 weeks despite physical therapy."}'

# Try breaking it: a past date, 45 units, a member who isn't your patient. Every problem is
# reported at once, with the field and how to fix it.

# 2. A reviewer picks up the next request from the queue.
curl -s -X POST localhost:8000/v1/reviewer/queue/claim -H "Authorization: Bearer $REVIEWER"

# 3. ...and decides every procedure at once (use the procedure IDs from step 2).
curl -s localhost:8000/v1/reviewer/requests/<request-id>/decision \
  -H "Authorization: Bearer $REVIEWER" -H 'Content-Type: application/json' \
  -d '{"procedures": [
        {"procedure_id": "<mri-id>", "decision": "approved"},
        {"procedure_id": "<therapy-id>", "decision": "denied",
         "reason": "Exceeds the visits supported by the documentation."}]}'

# 4. The member sees each procedure's decision, but not the note or the reasoning.
curl -s localhost:8000/v1/member/requests -H "Authorization: Bearer $MEMBER"

# 5. An admin sees the full history: who did what, and when.
curl -s localhost:8000/v1/admin/requests/<request-id>/audit-events -H "Authorization: Bearer $ADMIN"
```

| Who | Endpoints |
|---|---|
| Offices | `POST /v1/office/requests`, `GET /v1/office/requests`, `GET /v1/office/requests/{id}` |
| Members | `GET /v1/member/requests`, `GET /v1/member/requests/{id}` |
| Reviewers | `GET /v1/reviewer/queue`, `POST /v1/reviewer/queue/claim`, `GET /v1/reviewer/requests`, `GET /v1/reviewer/requests/{id}`, `POST /v1/reviewer/requests/{id}/decision` |
| Admins | `GET /v1/admin/requests`, `GET /v1/admin/requests/{id}`, `GET /v1/admin/requests/{id}/audit-events`, `POST /v1/admin/requests/{id}/reassign`, `GET /v1/admin/submission-attempts`, `GET /v1/admin/reviewer-workload` |

Partner IT teams should start with the **[integration guide](docs/integration-guide.md)**:
authentication, the request lifecycle, the error format, safe retries and tracing.

## How the code is organised

```
src/prior_auth/
  rules.py         Business rules for accepting a submission. Pure functions: no DB, no HTTP.
  codes.py         CPT / HCPCS / ICD-10 format checks.
  services/        Use cases (submit, claim, decide, reassign, ...). Each commits exactly once.
  api/             One router per audience (office, member, reviewer, admin), each with its own
                   request and response schemas.
  models.py        SQLAlchemy mappings.
  audit.py         Records who did what, in the same transaction as the change.
  identity.py      Token verification and role checks.
  errors.py        The single error format (RFC 9457 problem details).
  correlation.py   Per-request correlation IDs for logs, errors, audit and support.
  seed.py, dev_tokens.py   Synthetic data and local tokens.
migrations/        Alembic. The schema, including the constraints and triggers, lives here.
tests/             pytest against real PostgreSQL.
```

A request flows **router → service → rules / models**. Routers translate HTTP and pick the
response schema for their audience. Services load what the rules need, apply them, write the
change and its audit event, and commit. The rules don't know a database exists.

Where a rule changes, you change one place:

- **A submission rule** (the unit limit, the booking window, a new check): `rules.py`, plus a
  unit test in `tests/test_rules.py`. No database is needed to test it.
- **What one audience sees:** that audience's schema in `api/`. Members' schemas don't even have
  fields for clinical notes or reasoning, so those can't leak by accident.
- **A new audience** (auditors are next): a new router and schemas, plus a case in
  `services/requests.py:visible_to`, the one place that decides which requests a role can see.

## Decisions and assumptions

These are the places where the requirements were unclear, contradictory or silent, and what I
decided.

### Submitting

1. **"Today" is the practice's local date.** Offices run from Maine to Hawaii, so "has the
   procedure already happened?" depends on where the office is. Each practice has an IANA time
   zone. A Honolulu office at 7 pm on 9 March may still submit for 9 March, even though it's
   already 10 March in UTC and in Maine. The same date decides "more than a year out".
2. **Today is allowed; exactly one year out is allowed.** "Already happened" rules out
   yesterday, not later today. One year from 29 February is 28 February.
3. **More than 30 units is rejected unless the office confirms it.** "Almost always a typo"
   means sometimes it isn't (infusion drugs are billed in many small units). The office can
   resubmit with `high_units_confirmed: true` on that line. The flag is stored, so reviewers can
   see the office vouched for it.
4. **Every problem is reported at once**, each with the field, a stable code and a sentence that
   says how to fix it. That was the offices' main complaint.
5. **Offices identify patients by member number** (from the insurance card), not by our internal
   IDs, which their systems wouldn't know.
6. **"Not your patient" and "no such member" get the same answer, and coverage is only checked
   for your own patients.** Otherwise an office could probe for other people's membership or
   coverage. HIPAA's minimum necessary standard applies here.
7. **A request lists each procedure code once.** A code listed twice is rejected with a request
   to combine the units, because two decisions on the same code would be ambiguous.
8. **Codes are checked for format only.** Checking that a CPT code exists needs the AMA's
   licensed code set, which a take-home can't include. The checks sit in `codes.py`, ready to be
   swapped for a real lookup.
9. **Malformed submissions are rejected, not tolerated.** Unknown fields are errors, so a
   partner's typo (`date_of_servce`) fails loudly instead of being silently dropped.

### Reviewing

10. **Reviewers take the next request; they don't pick and choose.** "Pick up new requests from
    the queue" became `POST /reviewer/queue/claim`, which assigns the oldest request the
    reviewer is eligible for. Claims use `SELECT ... FOR UPDATE SKIP LOCKED`, so concurrent
    reviewers never get the same request and never wait on each other. Reviewers can *see* the
    queue (codes and dates only) without claiming.
11. **"A patient they treat" is an explicit treating relationship** between a reviewer and a
    member, maintained as reference data like coverage. It is checked when claiming (such
    requests never appear in the reviewer's queue), when an admin reassigns, and again when
    deciding, in case the relationship was added after the request was claimed.
12. **Only an admin can move a request.** The requirement says a request stays with its
    reviewer "until they decide it or an admin hands it to someone else", so there's no
    "unclaim". Admins can also assign a request straight from the queue. Decided requests can't
    be reassigned.
13. **A decision must cover every procedure, in one call**, and every denial needs a non-blank
    reason. Partial decisions are rejected and nothing is saved.
14. **Decisions are final, and the database enforces it.** Triggers refuse any update to a
    decided request or a decided procedure.

### Who sees what

15. **"Offices see the requests they submitted" means the practice's requests**, not only those
    the individual user submitted, because front-desk staff cover for each other. Who submitted
    each request is still recorded.
16. **Offices see denial reasons; members don't.** The requirement says reviewer reasoning is
    internal and members must never see it, but an office can't act on a denial (fix the
    documentation, appeal, choose another treatment) without the reason, and regulations
    increasingly require payers to give providers specific denial reasons. Reviewers' notes on
    *approvals* stay internal.
17. **Members see the minimum:** status, each procedure's code, units and decision, the provider
    and dates. No clinical note, reasoning, diagnosis code or reviewer identity.
18. **Reviewers see only the requests assigned to them**, plus the queue list, which shows
    dates and procedure codes but no patient details until a request is claimed.
19. **Requests you can't see are `404`, not `403`**, so nobody can confirm that someone else's
    request exists.

### Compliance and support

20. **Every change writes an audit event in the same transaction:** submitted, claimed,
    reassigned, decided. Each records the actor, their role, the time and the correlation ID.
    The `audit_events` table is append-only (a trigger rejects updates and deletes).
21. **"Approved with no record of who approved it" is impossible at the database level.** A
    check constraint requires `decided_by` and `decided_at` whenever a request is decided, and
    forbids them otherwise. That holds even if application code has a bug or someone edits rows
    by hand.
22. **Reading a request's details is audited too** (`request.viewed`). HIPAA expects covered
    entities to know who accessed protected health information. Lists are not recorded per
    item; that's a trade-off worth revisiting with compliance.
23. **Every submission attempt is recorded, including rejections and malformed JSON**, with its
    correlation ID, practice, user, outcome and the exact problems. The clinical payload is
    *not* stored for rejected attempts. Support finds an attempt by correlation ID, practice or
    time (`GET /v1/admin/submission-attempts`). Partners can send their own `X-Request-ID` so
    both sides share an identifier.
24. **Logs contain no patient data:** IDs, route templates and status codes only, each line
    tagged with the correlation ID.
25. **Support uses the admin role.** The brief doesn't list support as a separate group. With
    more time I'd give them a narrower role that can see submission attempts but not clinical
    notes.

### Integration

26. **Idempotency keys** make retries safe for partner systems: the same key and body returns
    the original request instead of a duplicate, and the same key with a different body is
    rejected. Keys are unique per practice, enforced by a unique constraint, so even two
    simultaneous retries can't both create a request.
27. **One error format everywhere** (RFC 9457 problem details) with stable machine-readable
    codes, and a versioned path (`/v1`).

### Identity and infrastructure

28. **Tokens are HS256 JWTs signed with a shared secret**, standing in for the identity service.
    In production I'd verify the identity provider's RS256 signatures against its JWKS
    endpoint. Only `identity.py` would change. The token's user must exist and its role must
    match the user's role.
29. **Runnable on AWS:** the container image runs on ECS Fargate (or App Runner) against RDS
    PostgreSQL. Migrations run as a one-off task before each deploy (Compose runs them on
    start-up, which is only fine locally). Configuration comes from environment variables, with
    the token secret in Secrets Manager. TLS terminates at the load balancer, and RDS encryption
    at rest is on, as HIPAA's safeguards expect.

## What I'd do next

- **Notify offices of decisions** (wishlist): write a notification row in the same transaction
  as the decision (an outbox), and have a worker deliver it as a signed webhook with retries.
- **Auditors:** a read-only role with its own router: all requests and audit trails, no
  assignment powers.
- A **narrower support role** (see 25), and **rate limiting** per partner.
- **Real code-set validation** (CPT, HCPCS, ICD-10-CM), including whether a code is valid on the
  date of service.
- **Cursor pagination** for large lists, and a **request-timeout / stale-claim report** so
  admins can spot requests sitting with an absent reviewer.
- **Retention and archival** policies for audit and attempt data, agreed with compliance.

## How I used AI

I built this with Claude Code (Anthropic's coding agent, running Claude Opus) in my terminal.
I'm describing what actually happened, including what went wrong.

**What I asked it to do.** I gave it the challenge brief and asked it to plan and build the
service with me: work through the ambiguous requirements and propose decisions, design the
schema and the module layout, write the code, the tests, the Docker and CI setup, and these
docs. The code, tests and documentation were generated by the AI, including the decisions
listed above, which it proposed. I own the result and will walk through any line of it.

**Where it got things wrong**, all caught by the tests it wrote and then fixed:

- **A CHECK constraint that didn't check.** The rule "a denial needs a reason" was first written
  as `length(btrim(decision_reason)) > 0`. With a NULL reason that expression is NULL, and
  PostgreSQL treats a NULL CHECK result as a pass, so a denial with no reason was accepted. A
  database-level test caught it; the fix uses `coalesce`. This is exactly the kind of bug the
  audit finding was about.
- **Rows inserted in the wrong order.** Audit events and submission attempts referenced the
  request by a foreign key column, but no ORM relationship was declared, so SQLAlchemy didn't
  know to insert the request first and the first submission failed with a foreign key
  violation. Fixed by declaring the relationships.
- **An ICD-10 pattern that accepted `M54.`** (a trailing dot with nothing after it). Caught by
  the parametrised format tests; the optional dot and the characters after it are now one
  group.
- **Every test token "expired".** Test tokens were minted with the tests' fixed clock (March
  2026), but the JWT library checks expiry against the real clock. Tokens now use real time,
  and only business logic uses the injectable clock.
- **An import cycle** between the correlation-ID module and the error module in the first
  draft. The middleware moved to `main.py`.
- **Model and migration drift.** The hand-written migration had a partial index the models
  didn't declare. `alembic check` caught it, and a test now runs that check so it can't happen
  silently again.

**What I decided myself:** how the work was delivered rather than how the code works. I chose
to have it build in reviewed steps on a branch, with a pull request and CI, and with the commit
history split into logical commits. I also made the calls on repository visibility and commit
identity. I'm writing this section plainly because the brief asks for an honest account, and the
walkthrough is where I'll show that I understand the code.
