# Integration guide

For provider groups connecting their own systems (an EHR or practice-management system) to the
Prior Authorization API. The interactive reference for every endpoint and field is served by the
API itself at `/docs` (OpenAPI JSON at `/openapi.json`). This guide covers what the reference
doesn't: how the pieces fit together, and how to handle errors and retries.

## The basics

- **Base path:** all endpoints are under `/v1`. Breaking changes will come as `/v2`; within `/v1`
  we only add things (new endpoints, new optional fields, new error codes). Ignore response
  fields you don't recognise.
- **Format:** JSON in and out, UTF-8. Dates are `YYYY-MM-DD`; timestamps are ISO 8601 in UTC.
- **Authentication:** every call needs `Authorization: Bearer <token>`, where the token comes from
  our identity service and identifies a user at your practice. Your systems act as office users,
  so you use the endpoints under `/v1/office`.

## Submitting a request

```http
POST /v1/office/requests
Authorization: Bearer <token>
Content-Type: application/json
Idempotency-Key: 3f0c9a5e-6f7e-4d8e-9b8a-1f3e2d4c5b6a
X-Request-ID: your-own-trace-id-123

{
  "member_number": "OXH100001",
  "diagnosis_code": "M54.16",
  "date_of_service": "2027-01-15",
  "procedures": [
    {"code": "72148", "units": 1},
    {"code": "97110", "units": 12}
  ],
  "clinical_note": "Radicular pain for 8 weeks despite physical therapy."
}
```

| Field | Rules |
|---|---|
| `member_number` | From the member's insurance card. The member must be linked to your practice as a patient. |
| `diagnosis_code` | ICD-10-CM, with or without the dot (`M54.16` or `M5416`). |
| `date_of_service` | Your practice's **local** date. From today through one year from today. Past dates go to retro review, not here. The member must have coverage on this date. |
| `procedures` | 1 to 25 lines. Each `code` is CPT (`72148`, `0042T`) or HCPCS Level II (`E0601`); list each code once. `units` is at least 1. |
| `procedures[].high_units_confirmed` | More than 30 units of one procedure is rejected as a likely typo unless you set this to `true`. |
| `clinical_note` | Optional, up to 20,000 characters. Seen by our reviewers and your practice; never by the member. |

Unknown fields are rejected, not ignored, so a misspelled field name fails loudly.

**Responses**

- `201 Created`: the request was accepted. The body is the request; `Location` is its URL.
- `200 OK` with `Idempotent-Replayed: true`: a retry of a submission we had already accepted (see
  below). The body is the original request.
- `422`: rejected. Nothing was created. The body lists every problem; fix them all and resubmit.

## Errors

Every error has the same shape (`application/problem+json`):

```json
{
  "type": "about:blank",
  "status": 422,
  "code": "submission_rejected",
  "title": "The submission was not accepted.",
  "detail": "Fix every problem listed in errors, then submit again.",
  "correlation_id": "7c0d1f2b0c8a4e7e9a1b2c3d4e5f6a7b",
  "errors": [
    {
      "field": "procedures[0].units",
      "code": "units_need_confirmation",
      "message": "45 units of 72148 is more than 30, which is usually a typo. ..."
    }
  ]
}
```

- Branch your code on `code` (top-level and per error). Codes are stable; `title` and `message`
  wording may improve over time. Show `message` to your users, since it says what to fix.
- `field` points at the input using 0-based list indexes: `procedures[1].code`.

| Status | `code` | Meaning |
|---|---|---|
| 401 | `unauthenticated` | Missing, invalid or expired token. |
| 403 | `forbidden` | Your token's role can't use this endpoint. |
| 404 | `not_found` | No such request, **or** one your practice can't see. We don't say which. |
| 422 | `invalid_request` | The JSON doesn't match the schema (wrong type, missing field, unknown field). |
| 422 | `submission_rejected` | The submission breaks a business rule. See `errors`. |
| 500 | `internal_error` | Our fault. Retry with the same `Idempotency-Key`. |

Business-rule codes inside `errors` for submissions: `member_not_practice_patient`,
`no_active_coverage`, `date_of_service_in_past`, `date_of_service_too_far_ahead`,
`invalid_icd10_code`, `invalid_procedure_code`, `duplicate_procedure_code`, `units_not_positive`,
`units_need_confirmation`, `no_procedures`, `idempotency_key_reused`.

## Retrying safely: `Idempotency-Key`

Networks fail. If you send a submission and never see the response, you can't tell whether we
received it. Send a unique `Idempotency-Key` header (a UUID is ideal) with every submission and
keep it with your record of the submission. To retry, send the **same key and the same body**:

- If we created the request the first time, you get it back (`200`, `Idempotent-Replayed: true`)
  and no duplicate is created.
- If we didn't, it is processed as new.
- If you reuse a key with a *different* body, you get `422` with `idempotency_key_reused`. Use a
  new key for a new submission.

Keys are scoped to your practice. A rejected submission does not use up its key, so after fixing
the problems you may resubmit with the same key.

## Tracing a call: `X-Request-ID`

Every response carries an `X-Request-ID` header, and every error body repeats it as
`correlation_id`. If you send your own `X-Request-ID` (8 to 64 characters: letters, digits,
`.`, `_`, `-`), we use yours, so you can match our records to your logs. **Log it.** When you
contact support about a submission, quote it: support can see every submission attempt from your
practice, accepted or rejected, and exactly what was wrong with it.

## A request's life

```
pending  ──(a reviewer picks it up)──▶  in_review  ──(reviewer decides)──▶  decided
```

- `outcome` is empty until the request is decided, then `approved`, `denied` or
  `partially_approved`.
- Each procedure has its own `decision` (`approved` / `denied`). Denied procedures carry a
  `denial_reason`.
- Decisions are final. Appeals go through a separate process.

**Getting decisions.** There are no webhooks yet. Poll `GET /v1/office/requests/{id}`, or list
`GET /v1/office/requests?status=decided`. Once every few minutes per open request is plenty.

## Listing

List endpoints return `{"items": [...], "limit": 50, "offset": 0}`, newest first. Use `limit`
(1 to 100) and `offset` to page through; you've reached the end when you get fewer than `limit`
items.
