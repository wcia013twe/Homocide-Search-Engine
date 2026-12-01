# Research execution and acceptance criteria

The routine workflow is search → triage → retrieve → extract → validate → decide
whether another search adds value → code validated fields → human case review →
publication. Retrieved documents and extracted candidates have separate durable
checkpoints. A validation retry must not repeat retrieval, extraction, or search.

## Evidence rules

Search excerpts are discovery leads, never automatic coding evidence. Exact source
quotations are necessary but not sufficient: the validator receives surrounding
context and identifies the relationship actually supported. Death, discovery,
response, incident, and publication dates remain distinct. Nationality does not
establish race or ethnicity; weapon possession or issue does not establish ownership.
Automatic incident/death dates additionally require a recognizable date linked to an
explicit occurrence/death verb. Automatic firearm ownership requires explicit ownership
language. These conservative checks can leave unusual or multilingual phrasing for
human review; they are not a general natural-language entailment engine.

Original values and passages remain immutable. Normalized translations and date
formats are stored separately. Unresolved substantive alternatives remain available
for human review. Rejected claims are removed from active coding but retained in
the audit. Final coding cannot introduce a new inference that bypasses validation.

## Execution controls

- Fetch at most four documents concurrently, with two requests per initial host;
  every redirect retains public-address validation and IP pinning. Reuse retrieved
  and failed URL outcomes within an investigation.
- Revalidate new and affected subject/field claims. Broaden the candidate set when
  identity changes. Cache decisions by claims, context, profile, and rubric version.
- Stop after two searches without usable new evidence. Retrieval failures do not
  count as evidence saturation. Do not manufacture generic queries from empty fields.
  Recheck queued queries against resolved fields. Continue research starts an explicit
  follow-up investigation linked to the case.
- Routine allowance is ten minutes, seven searches, 24 model calls, and 500,000
  reserved/recorded model tokens. Research reserves one call and 64,000 tokens for
  final coding. Time preflight reserves final coding and saving time. External I/O
  and persistence can still overrun the routine target; this is not a hard wall-clock
  cancellation guarantee.
- Model transport has one attempt, a ten-second connection timeout and a 90-second
  read timeout. Triage and field validation allow two explicit correction attempts.
  Extraction selects numbered source passages; the app attaches original text and offsets.
  One invalid-reference correction attempt is allowed while retaining already valid claims.
  These attempts consume the same allowance; there are no hidden SDK model retries.
- When endpoint prices are configured, each call saves a versioned rate snapshot
  and cost reservation. The default configured-price model allowance is USD 5,
  configurable with `HR_RESEARCH_MODEL_BUDGET_USD`. This is a model estimate, not an
  invoice or a total search-plus-model dollar cap. Unpriced endpoints use token/call
  limits and show cost as unavailable. Missing receipts retain reserved usage.
- Allowance exhaustion preserves findings and hands off to review. Unexpected
  provider failures retain checkpoints for retry.

Publication status polls independently of the review form. Publication retries must
write the approved snapshot idempotently without repeating research.

## Release verification

Apply additive migration `009_usage_reservations.sql` through queue setup before
activating the matching app and worker. Preserve legacy checkpoint node names.
Stage immutable app/worker files together and verify both deployment paths.

Required regressions cover excerpt rejection, event/attribute relation mismatch,
retraction, original/normalized values, extraction-preserving retry, bounded fetching,
budget exhaustion, versioned prices, case approval, and idempotent publication.

Pilot targets, not measured guarantees: median routine completion ≤8 minutes,
90th percentile ≤10 minutes, at least 19 of 20 investigations reaching review without
manual recovery, no loss of adjudicated supported facts, no known date/ownership/
identity/excerpt errors, and at least 95% wall-time attribution. A single successful
investigation cannot establish these rates. Measure acceptance separately from
performance so faster runs with missing evidence cannot pass.
