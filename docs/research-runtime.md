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

New hosted investigations start with broad discovery from the supplied incident query.
After the first validation pass, the planner follows gaps with targeted searches,
source fetches, or rereads. Both stages share one investigation usage allowance.
Coverage verification runs before final coding and can reopen research.
Each pass has an eight-minute delivery window,
checked before research nodes and final verification. Finish the in-flight step,
code the already validated profile, and save partial results when the window expires.
This is not a hard cancellation or completeness guarantee. Automatic slices retain
the deadline; explicit continuation of terminal incomplete results starts a new window
and keeps the existing usage totals.
The stopping state reuses the existing allowance-finalization route and preserves
all collected sources, extracted claims and cached validation for later continuation.

Progress counts new supported field/value pairs, normalized for presentation,
not new claim IDs. Corroborating captures and removal of claims do not reset the
consecutive-search stall counter. Both claim deltas and new-fact counts remain in
the audit so their distinction can be inspected.

Comprehensive planning selects one search, focused reread, or finish action after
each evidence update. It can also fetch exact HTTP(S) links discovered in saved
sources without another search. The same public-address and redirect checks apply.
Text PDFs are supported up to 100 pages within the existing download size limit;
encrypted/image-only PDFs remain explicit retrieval failures. Failed URLs are not
automatically retried. Planner context includes retrieval errors, discovered links,
rejected candidates and the last validated-evidence delta.

Comprehensive planning selects its next action after
each evidence update. Code computes field coverage from validated claims and recorded
work; the model supplies research judgments separately. A model assessment cannot
create supported evidence or substitute for an actual recorded field attempt.
Final verification can return to research. Blocked, unexamined, unprocessed or
supported-but-uncoded work is reported as incomplete rather than verified complete.

Validation commits at most eight claims per graph checkpoint, caching each completed
batch against its claims, evidence context and profile. Retry resumes the first
uncached batch, and the profile changes only after the complete candidate set passes
validation. Model input excludes prior decision/audit payloads; full exchanges remain
in audit artifacts. Allowed decision vocabularies are checked locally to avoid the
serving endpoint's aggregate enum-value limit. Query checks reject reordered and
strongly overlapping terms, but do not prove semantic novelty or exhaustive research.
If the planner still repeats completed work after two correction attempts, the graph
preserves coding and hands off as `research_incomplete`, including when this happens
during final verification. This is a stalled-planner outcome, not proof of exhaustive
research. Other invalid responses and transport failures remain explicit failures.
After every field has been attempted, three consecutive searches without a change
to validated claims require a strategy change. Further search must cite a collected
source establishing a concrete new lead; useful fetches and rereads remain eligible.
The derived work list prioritizes untouched fields and excludes completed rereads
by subject, field and source content version. Legacy aliases resolve only when unambiguous.
Unrelated retrieval failures never block untouched fields. Closing assessments cite
recorded field-specific attempts; references establish provenance, not exhaustiveness.
Comprehensive planning uses one model call per committed node, with at most two
focused recovery attempts. Rejections are audited even when recovery fails. Worker
continuation preserves that allowance; explicit human Resume records a new attempt
and resets the allowance while preserving action and rejection history.

Comprehensive execution yields at a committed graph boundary after a 480-second
worker slice and atomically queues continuation of the same investigation. A slow
node can overrun this slice; it is not a hard cancellation deadline. Abrupt process
death still requires explicit retry. Resume on an incomplete comprehensive result
reopens planning without discarding evidence or search history.
Short worker heartbeat and stage writes reuse the existing connection pool, scoped
by connection settings including search_path. Command advisory locks and graph
checkpoint sessions retain dedicated connections.

- Fetch at most four documents concurrently, with two requests per initial host;
  every redirect retains public-address validation and IP pinning. Reuse retrieved
  and failed URL outcomes within an investigation.
- Revalidate new and affected subject/field claims. Broaden the candidate set when
  identity changes. Cache decisions by claims, context, profile, and rubric version.
- Stop after two searches without usable new evidence. Retrieval failures do not
  count as evidence saturation. Do not manufacture generic queries from empty fields.
  Recheck queued queries against resolved fields. Continue research starts an explicit
  follow-up investigation linked to the case.
- The investigation allowance is seven searches, 24 model calls, and 500,000
  reserved/recorded model tokens. Research reserves one call and 64,000 tokens for
  final coding. Time preflight reserves final coding and saving time. External I/O
  and persistence can still overrun the routine target; this is not a hard wall-clock
  cancellation guarantee.
- Model transport has a ten-second connection timeout and a 90-second read timeout.
  HTTP 429 permits two retries, honoring Retry-After up to 60 seconds; longer
  cooldowns fail without retrying early. Without that header, delays are 5 and 15
  seconds. Other transport errors are not replayed. Each attempt is usage-accounted.
  Triage and field validation allow two explicit correction attempts.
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

### Minimum end-to-end acceptance milestone

Review readiness and research completeness are separate. A comprehensive run with
nonempty validated automatic coding can reach `ready_for_case_review` while
`research_verification.status` remains `incomplete`. Preserve its stopping reason,
unknown fields, evidence references and optional explicit continuation. An incomplete
run without coded results remains `research_incomplete`; do not count it as a pass.

After an invalid fetch or reread proposal, the correction cycle permits only a new
search or a referenced finish. Closing assessments are accepted only on finish;
discard them on work actions so premature explanations cannot block useful work.
The existing correction limit still bounds planner recovery.

The functional milestone requires two consecutive fresh isolated live investigations
on frozen code, nonempty source-backed coding without manual rescue, checkpoint
restart without duplicate committed work, and real case review plus queued publication
whose persisted isolated row matches the approved snapshot. Record timings, searches,
model/tool calls, recoveries and stopping reasons. The acceptance harness uses a
30-minute external watchdog: expiry is a failed test, never proof of completeness.
Research exhaustiveness, accuracy optimization and production deployment are later
milestones; this does not relax evidence provenance or the publication review checks.

Apply additive migrations `009_usage_reservations.sql` and `010_research_mode.sql` through queue setup before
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
