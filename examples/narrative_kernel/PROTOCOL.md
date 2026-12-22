# Narrative Kernel Protocol v0.1.0

Status: **experimental draft**. Protocol version: **0.1.0** (SemVer).
Scope: a standalone minimal narrative coordinate kernel. It is not a full
game engine and makes no losslessness claim.

## 1. Version fields and compatibility

- The module exports `PROTOCOL_VERSION = "0.1.0"`.
- `NarrativeKernel.protocol_version` exposes the same string.
- Every `CommitReceipt` carries `protocol_version` (default `"0.1.0"`) so a
  persisted receipt records which protocol produced it.
- Version format is `MAJOR.MINOR.PATCH` (SemVer).
  - `PATCH`: clarifications and bug fixes; no object shape, operation
    signature, or invariant change.
  - `MINOR` (while `0.x`): may add objects, operations, fields, or proposal
    kinds. Producers must not silently relax an existing invariant.
  - `MAJOR`: breaking changes to required fields, operation semantics, or
    invariants.
- **Compatibility strategy for `0.x`**: there is no long-term stability
  promise. A consumer pins the protocol version it was built for and checks
  `receipt.protocol_version`. Unknown optional fields may be ignored; a
  missing required field or an unknown `MAJOR` must be rejected. Within
  `0.1.x`, existing invariants and required fields are preserved.
- Unknown future proposal `kind` values are rejected by `propose` in v0.1.0;
  only `fact` is supported.

## 2. Objects

All objects are immutable (frozen dataclasses). Collections exposed by the
kernel are read-only snapshots.

### 2.1 `TextRevision`

| field | type | meaning |
|---|---|---|
| `revision_id` | non-empty string | unique id in one kernel |
| `session` | non-empty string | narrative session / coordinate scope |
| `round` | non-negative integer | round coordinate |
| `kind` | non-empty string | text channel (e.g. `scene`) |
| `text` | non-empty string | source text; immutable |
| `quote` | string | optional caller-supplied quote metadata |
| `hash` | string | SHA-256 hex digest of UTF-8 `text` |

A coordinate is `(session, round, kind)`.

### 2.2 `TextAnchor`

| field | type | meaning |
|---|---|---|
| `anchor_id` | non-empty string | unique id in one kernel |
| `session` | non-empty string | inherited from the revision |
| `round` | non-negative integer | inherited from the revision |
| `revision` | non-empty string | referenced `revision_id` (alias property `revision_id`) |
| `quote` | non-empty string | exact source substring |
| `source_span` | `(start, end)` integers | `0 <= start < end`; `text[start:end] == quote` |
| `status` | `active` \| `stale` \| `superseded` | lifecycle state |

### 2.3 `Proposal`

| field | type | meaning |
|---|---|---|
| `id` | non-empty string | unique id in one kernel |
| `session` | non-empty string | proposal session |
| `round` | non-negative integer | proposal round |
| `kind` | non-empty string | v0.1.0: `fact` only |
| `payload` | immutable mapping | for `fact`: `{"key": non-empty string, "value": any}` |
| `evidence_anchor_ids` | tuple of strings | anchor ids; may be empty at proposal time, never at commit |
| `status` | `pending` \| `accepted` \| `rejected` \| `deferred` \| `committed` | lifecycle state |

### 2.4 `Decision`

| field | type | meaning |
|---|---|---|
| `id` | non-empty string | unique id in one kernel |
| `proposal_id` | non-empty string | decided proposal |
| `status` | `accepted` \| `rejected` \| `deferred` | outcome |
| `reason` | non-empty string | why the outcome was chosen |

### 2.5 `CommitReceipt`

| field | type | meaning |
|---|---|---|
| `id` | non-empty string | receipt id |
| `proposal_id` | non-empty string | committed proposal |
| `writes` | tuple of `(key, value)` pairs | exact committed writes |
| `evidence` | tuple of anchor ids | evidence used at commit time |
| `idempotency_key` | non-empty string | key binding the retry to this operation |
| `actor` | non-empty string | who invoked the commit |
| `protocol_version` | string | protocol version that produced the receipt |

## 3. Operations

All operations are methods on `NarrativeKernel`. Rejections raise a subclass
of `KernelError`; no partial visible state is left behind.

### 3.1 `add_revision(session, round, kind, text, quote="", revision_id=None) -> TextRevision`

- Validates non-empty session/kind/text, non-negative integer round, optional
  quote string, and uniqueness of explicit `revision_id`.
- Computes and stores the SHA-256 hash.
- Marks every **active** anchor whose referenced revision has the same
  `(session, round, kind)` coordinate and a different revision id as `stale`.
- Stores the revision as current for its coordinate.
- Rejections: `InvalidRevision`, `RevisionExists`.

### 3.2 `create_anchor(revision_id, quote, span=None, anchor_id=None) -> TextAnchor`

- Requires the revision to exist and to be the current revision for its
  coordinate.
- Requires `quote` to occur in the text. If `span` is omitted, the first
  occurrence is used. If `span` is supplied, it must be in range and
  `text[start:end] == quote`.
- Creates an `active` anchor with session/round inherited from the revision.
- Rejections: `RevisionNotFound`, `RevisionNotCurrent`, `InvalidAnchor`.

### 3.3 `propose(session, round, kind, payload, evidence_anchor_ids=(), proposal_id=None) -> Proposal`

- Validates coordinate, supported `kind` (`fact`), payload `{"key", "value"}`,
  and uniqueness of an explicit proposal id.
- Every provided evidence anchor id must exist and belong to the same
  `session`. Staleness is checked again at commit time.
- Stores a `pending` proposal. Does **not** modify committed state.
- Rejections: `InvalidProposal`, `InvalidPayload`, `EvidenceNotFound`,
  `EvidenceSessionMismatch`, `ProposalExists`.

### 3.4 `decide(proposal_id, status, reason) -> Decision`

- Only a `pending` proposal can be decided, exactly once.
- `status` must be `accepted`, `rejected`, or `deferred`; `reason` is required.
- Stores the decision and changes the proposal status to the decision status.
- Does **not** modify committed state.
- Rejections: `ProposalNotFound`, `InvalidDecision`, `ProposalNotPending`.

### 3.5 `commit(proposal_id, idempotency_key, actor) -> CommitReceipt`

The single write port. In order:

1. If `idempotency_key` already has a receipt:
   - same `proposal_id` → return the existing receipt unchanged;
   - different `proposal_id` → raise `IdempotencyConflict`.
2. The proposal must exist and have status `accepted`. Pending, rejected,
   deferred, and already-committed proposals are rejected
   (`ProposalNotAccepted`, `AlreadyCommitted`).
3. Evidence must be non-empty (`NoEvidence`). Every evidence anchor must
   exist, be `active`, belong to the proposal session, reference the current
   revision of its coordinate, and still match its quote/span
   (`EvidenceNotFound`, `EvidenceNotActive`, `EvidenceSessionMismatch`).
4. Payload is converted to writes (`key`, frozen `value`).
5. After all validation succeeds, the new state map and the receipt are
   installed together; the proposal becomes `committed`.

If any step above fails, committed state, receipts, and the proposal status
remain exactly as they were. Rejections: `InvalidCommit`,
`IdempotencyConflict`, `ProposalNotFound`, `AlreadyCommitted`,
`ProposalNotAccepted`, `NoEvidence`, `EvidenceNotFound`, `EvidenceNotActive`,
`EvidenceSessionMismatch`, `InvalidPayload`.

### 3.6 `resolve_anchor(anchor_id) -> TextAnchor`

Read-only. Returns the anchor only if it is `active`, references the current
revision for its coordinate, and its quote still equals the revision text at
`source_span`. Rejections: `AnchorNotFound`, `AnchorNotActive`,
`InvalidAnchor`.

### 3.7 `mark_stale(anchor_id) -> TextAnchor`

Changes an `active` anchor to `stale`. An already-stale anchor is returned
unchanged (idempotent). A `superseded` anchor cannot become stale. Rejections:
`AnchorNotFound`, `AnchorNotActive`.

### 3.8 `supersede(anchor_id, successor_id) -> TextAnchor`

Replaces an `active` anchor with another `active` anchor in the same session
and returns the old anchor with status `superseded`. The successor remains
`active`. Rejections: `AnchorNotFound`, `InvalidAnchor`, `AnchorNotActive`.

## 4. Invariants

1. **Revision immutability.** A stored `TextRevision` never changes; its
   `hash` always equals SHA-256 of its UTF-8 `text`.
2. **Valid anchors.** Every stored anchor satisfies
   `revision.text[start:end] == quote` and
   `0 <= start < end <= len(revision.text)`.
3. **Anchor status domain.** Anchor status is always one of `active`,
   `stale`, `superseded`; stale/superseded anchors are never evidence.
4. **Active means current.** An active anchor refers to the current revision
   of its `(session, round, kind)` coordinate. Adding a revision at that
   coordinate makes older active anchors there stale.
5. **Proposal status domain.** Proposal status is always one of `pending`,
   `accepted`, `rejected`, `deferred`, `committed`; exactly one decision is
   recorded per decided proposal.
6. **Pending is not fact.** `propose` and `decide` never modify committed
   state. `accepted` only makes a proposal eligible for commit.
7. **No evidence, no write.** `commit` never writes for a proposal with zero
   evidence anchors or with any non-active evidence anchor.
8. **Single write port.** Only `commit` modifies committed state; an external
   reader sees only a read-only snapshot.
9. **Atomic rejection.** A rejected commit leaves committed state, receipt
   set, and proposal status unchanged; no half-write is observable.
10. **Idempotent commit.** For a given `idempotency_key`, at most one commit
    takes effect. Repeating the same key for the same proposal returns the
    same receipt and does not write again; reusing the key for another
    proposal is rejected.
11. **Receipt completeness.** Every successful commit produces exactly one
    `CommitReceipt` containing proposal id, writes, evidence, idempotency key,
    actor, and protocol version.
12. **Session isolation.** Evidence anchors must belong to the same session
    as the proposal; supersession stays within one session.

## 5. AI output boundary: `request_ai_output` is not completion

`request_ai_output` (an optional host-side helper, not an operation of this
v0.1.0 kernel) is only a **request for candidate content**. Its return value
is untrusted proposal material:

- it must never be treated as committed state, a `Decision`, or a
  `CommitReceipt`;
- it must never report a state change as "done" or "written";
- it may be fed into `propose`, then must pass `decide` and `commit` with
  active evidence before any state changes.

Completion is proven only by a `CommitReceipt` returned by `commit`, with
matching `proposal_id`, `writes`, `evidence`, `idempotency_key`, and
`protocol_version`. A request call alone — even one that returns
well-formed text — is **not** completion.

## 6. Out of scope for v0.1.0

- Full COC engine integration or the 26-module architecture.
- Generation-time tool writes / owner authority.
- Real LLM transport, API keys, retries, or prompt management.
- Persistence, concurrency, distributed consensus, or version migration.
- Any claim of lossless capture of narrative meaning.
