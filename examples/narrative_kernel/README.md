# Narrative Kernel v0.1.0

**Experimental.** A tiny, dependency-free "narrative coordinate" kernel: it
keeps immutable text revisions and quote anchors, lets an AI *propose* a
change, records a separate decision, and writes committed state through one
single write port with an idempotent receipt. It is a standalone example, not
a complete game engine, and it does **not** claim losslessness or full
narrative coverage.

## What

Five small objects model the path from source text to committed state:

- `TextRevision` — immutable text version with a SHA-256 hash.
- `TextAnchor` — a quote + span into one revision, with status
  `active` / `stale` / `superseded`.
- `Proposal` — an AI/player candidate with evidence anchor ids and status
  `pending`.
- `Decision` — `accepted` / `rejected` / `deferred` plus a reason.
- `CommitReceipt` — proof that an accepted, evidence-backed proposal was
  committed once; carries writes, evidence, idempotency key, actor, and the
  protocol version.

## Why

LLM output is a proposal, not a fact. The kernel makes that split physical:
text stays immutable, anchors point back to exact quotes, pending or merely
accepted proposals do not touch state, and only `commit()` can write. If
evidence disappears or the text is rewritten, the old anchor becomes stale
and the write is refused.

## Quickstart

From the repository root, using only the Python standard library (no API key,
no real model):

```bash
python -B examples/narrative_kernel/demo.py
python -B examples/narrative_kernel/test_narrative.py
python -B tests/test_narrative_kernel_example.py
```

The scripts use a deterministic fake LLM. They need no network, no key, and
should finish in seconds.

## Demo output

```text
narrative-kernel v0.1.0 demo
[1] revision rev-0001 added: 桌上放着一截干枯的东西，在灯下泛着灰白。
[2] anchor anc-0001 (active) span=(6, 11) quote='干枯的东西'
[3] fake LLM proposed prop-0001 (dry_thing='那截骨头'); status=pending; state={}
[4] decision dec-0001: accepted (anchor '干枯的东西' supports '那截骨头'); state still {}
[5] commit receipt rcpt-0001: writes=[('dry_thing', '那截骨头')] evidence=['anc-0001']; state={'dry_thing': '那截骨头'}
[6] duplicate submit returned the same receipt rcpt-0001; state={'dry_thing': '那截骨头'}
[7] text rewritten to revision rev-0002: old anchor anc-0001 -> stale
    resolving the old anchor is refused: AnchorNotActive: anchor 'anc-0001' is 'stale', not active
[8] new anchor anc-0002 (active) span=(2, 6) quote='那截骨头'
[9] no-evidence candidate prop-0002 rejected at commit: NoEvidence: proposal has no evidence anchors; nothing may be written
[10] final state unchanged after rejection: {'dry_thing': '那截骨头'}
DEMO OK
```

(The exact anchor ids and output are deterministic for a fresh kernel; see
the script for the current formatting.)

## Guarantees

- **Immutable text.** `TextRevision` is frozen; `hash` is the SHA-256 of the
  UTF-8 text.
- **Validated anchors.** `create_anchor` checks the quote and span against the
  referenced revision; an anchor can only be created on the current revision
  of its `(session, round, kind)` coordinate.
- **Rewrite invalidates evidence.** Adding a revision at the same coordinate
  marks older active anchors at that coordinate `stale`. Stale and superseded
  anchors cannot resolve and cannot be used as evidence.
- **No evidence, no write.** `commit` refuses proposals with no evidence and
  refuses any evidence anchor that is not active.
- **Pending/accepted are not facts.** Only `commit` mutates committed state;
  `accepted` merely makes a proposal eligible for commit.
- **Rejection leaves no half-write.** Validation happens before the new state
  is swapped in; a failed commit leaves state, receipts, and proposal status
  unchanged.
- **Idempotent commit.** Repeating the same `idempotency_key` for the same
  proposal returns the original `CommitReceipt` and does not write again.
  Reusing a key for a different proposal is rejected.
- **Single writer.** State is read-only from outside; `commit` is the only
  write port.

The executable list of 26 assertions is in `test_narrative.py`. The formal
object/operation/invariant description is in [PROTOCOL.md](PROTOCOL.md).

## Limitations

- **v0.1.0 is experimental** and in-memory only: no persistence, no
  concurrency control, no multi-process locking, no migration tooling.
- Not a full COC engine and not connected to any 26-module engine; no tools,
  no rounds, no owner/authority model for generation-time writes.
- The demo is a **fake LLM**; no real model, no API key, no network.
- "Lossless" is not claimed. Text hashes detect content identity, not
  semantic equivalence or narrative quality.
- Span matching is plain substring matching; no fuzzy matching, Unicode
  normalization, or duplicate-quote disambiguation beyond the first match or
  an explicitly supplied span.
- Only the `fact` proposal kind with a `{key, value}` payload is supported in
  this version.
- Staleness is coordinate-based (`session`, `round`, `kind`); a new revision
  at the same coordinate invalidates older anchors there by design.
- The kernel does not call `request_ai_output` itself; any host request for
  AI output only produces candidate content and must not be reported as a
  completed state change.
