# Narrative Coordinates

**A state-and-provenance architecture for LLM game masters**

Status: **experimental architecture note / design proposal, v0.3**  
Protocol: **Narrative Kernel Protocol 0.1.0** (`examples/narrative_kernel/PROTOCOL.md`)  
Reference implementation: **`examples/narrative_kernel/`** (in-memory, fake-LLM demo)  
Date: 2026-12

> This document *proposes* an architecture. It does not claim a validated
> methodology, a standard, mathematical novelty, or "lossless" narrative
> generation. The reference kernel is a minimal slice, not the complete COC
> engine.

**Revision v0.3:** the architecture is unchanged. This revision
updates the baseline to the current open-source candidate (494 files; 240/240
target tests; §7.1 readout matrix), and records the CI Linux job as
added-but-not-yet-run.
The protocol remains `Narrative Kernel Protocol 0.1.0`; this is not a new
protocol or a claim of full S0–S7 completion.

---

## 中文摘要

**叙事坐标系**是一套面向 LLM 游戏主持人的状态与来源架构：把原文版本、证据锚点、候选提案、裁决和提交回执分开建模；LLM 只提出候选，程序只按证据与权限提交；当前叙事/未裁剪 HIS 是本轮时效权威，状态账本是跨回合持久记录，工具调用是意图而不是事实。本项目先给出一个可运行的最小叙事内核与协议 0.1.0，并维护 0.4.0-alpha 的 COC 开源参考引擎；完整 S0–S7 仍是后续目标。**它不是“傅里叶变换”，不声称无损，也不声称已经解决所有幻觉/矛盾。**

---

## 1. The problem

LLM game masters lose the connection between what was said and what is in the
world. Typical failure modes:

- The model summarizes long history into a shorter prompt; details disappear
  or are rewritten.
- A proposition ("there is a dry thing on the table") becomes an entity; a
  later, clearer name ("that bone") becomes a second entity or is forgotten.
- A tool writes state before the final narrative is settled. A repair,
  truncation, or conflict can leave the ledger disagreeing with what the
  player actually read.
- Retrieval (RAG) can bring back relevant passages, but it does not make the
  passage an authoritative coordinate, nor does it record which evidence
  justified a state change.
- "The LLM said it" and "the world committed it" are different records, but
  most systems store them in the same layer.

Longer context helps some cases; it does not create provenance. A narrative
engine needs a way to answer: **which text, which revision, which quote, which
proposal, which decision, and which commit produced this state?**

## 2. Proposal: a narrative coordinate system

The architecture has three kinds of objects and three authority layers.

### 2.1 Three authority layers

| Layer | Authority | Not authority for |
|---|---|---|
| KP / game-master narrative | What happens in the current round/scene; current, untrimmed HIS | Durable state by itself |
| Committed state ledger | Committed, provenance-bearing state across rounds; entities, records, status, time, placements | Overriding a newer narrative without a conflict decision |
| Tool / AI proposals | Intent and candidate meaning | State until evidence and commit |

The KP is **not only a renderer**:

- for already-committed state, it is a renderer;
- for the current round's new events, it is an author with time-limited
  authority.

The program does not decide whether a story event "really happened" by fiat.
It validates structure, evidence, permissions, and consistency, and records
what was committed. When the current narrative and the ledger conflict, the
system must make a visible decision or defer, not silently overwrite either
side.

### 2.1a "Fact" means committed state, not truth

In this document, **fact** is shorthand for a *committed state record with
provenance*, not for objective truth about the fictional world.

The program does not extract truth from text and cannot validate whether a
proposal is semantically correct. It does hold:

- write authority;
- the evidence and commit boundary;
- provenance, version, owner and rollback records.

The semantic judgement — whether a story event happened, what an NPC meant,
whether a contradiction exists — remains with the AI or the human. The
engine's contribution is that such a judgement is not silently promoted into
durable state; it must pass an explicit proposal/decision/commit boundary.

### 2.2 Five core objects

```text
TextRevision → TextAnchor → Proposal → Decision → CommitReceipt → State
```

| Object | Role |
|---|---|
| `TextRevision` | An immutable version of a piece of narrative text; carries session/round/channel, text, and hash |
| `TextAnchor` | A quote and span into one revision; status `active / stale / superseded`; the stable coordinate, not just a character offset |
| `Proposal` | A candidate change from AI or player; evidence anchor ids; never a fact by itself |
| `Decision` | `accepted / rejected / deferred`, with a reason; still does not write state |
| `CommitReceipt` | Proof that an accepted, evidence-backed proposal was committed once; writes, evidence, idempotency key, actor, protocol version |

The objects are deliberately small and language-neutral. The v0.1.0 protocol
and its field tables are in `examples/narrative_kernel/PROTOCOL.md`.

### 2.3 Coordinates versus transport primitives

The project's five interface primitives are a *transport/control layer*:

- `inject_context`
- `inject_hidden_instruction`
- `register_tool`
- `validate_ai_output`
- `request_ai_output` (currently an experimental async helper with no
  production consumer; it is **not** counted as a stable primitive)

They answer "what can the AI see / call / return?" They are not coordinates.
The coordinates are `TextRevision`, `TextAnchor`, and the session/round/
revision fields carried by proposals and receipts. A protocol proposal should
version both layers, but must not confuse them.

Mainline (intended):

```text
S0 context / committed baseline
→ S1 KP narrative + tool intents
→ S2 narrative-completeness gate
→ S3 evidence / recheck gate
→ S4 candidate / entity / state resolution
→ S5 deferred-intent settlement
→ S6 conflict decision + unique commit
→ S7 history / display / snapshot
```

v0.1.0 implements only the small kernel chain, not the full engine pipeline.

## 3. Invariants (the important part)

1. **Text is immutable per revision.** A `TextRevision` never mutates; its
   SHA-256 hash identifies its UTF-8 text.
2. **A quote is real.** Every anchor satisfies
   `revision.text[start:end] == quote`, `0 <= start < end`.
3. **A revision edit invalidates its old coordinates.** A new revision at the
   same `(session, round, kind)` coordinate marks older active anchors
   `stale`; they cannot resolve or be used as evidence.
4. **Pending and accepted are not facts.** `propose` and `decide` never
   mutate committed state; acceptance only makes a proposal eligible.
5. **No evidence, no write.** `commit` requires at least one active evidence
   anchor; no-evidence and stale-evidence proposals are rejected.
6. **No half-write.** Validation happens before the new state and receipt are
   installed together; a rejected commit leaves state, receipts, and proposal
   status unchanged.
7. **Idempotent commit.** Same key + same proposal returns the original
   receipt; same key + a different proposal is a conflict. A key never writes
   twice.
8. **Single write port.** State is read-only from outside; only `commit`
   changes it.
9. **Receipt completeness.** Every commit has a receipt with proposal id,
   writes, evidence, idempotency key, actor, and protocol version.
10. **Session isolation.** Evidence belongs to the proposal's session; no
    cross-session resolution.
11. **Status is a first-class part of a coordinate.** An anchor has
    `active / stale / superseded`; anchors are not deleted when they become
    invalid. History is retained and explicitly superseded.
12. **Retroactive decisions are explicit.** If a later valid narrative
    contradicts an earlier committed fact, the engine must record a
    supersession/decision/rejection — not silently rewrite the old record.

Invariants 1–11 are executable in the reference kernel. Invariant 12 is a
target invariant for the full engine; it is not yet a completed engine
feature.

## 4. What the reference kernel and 0.4.0-alpha engine implement

`examples/narrative_kernel/` is intentionally standalone and dependency-free:

- immutable `TextRevision` with SHA-256;
- `TextAnchor` validation and stale/superseded lifecycle;
- `Proposal / Decision / CommitReceipt`;
- single write port, atomic rejection, idempotent commit;
- deterministic fake LLM demo:
  - "干枯的东西" → "那截骨头";
  - rewrite makes the old anchor `stale`;
  - a no-evidence proposal is rejected;
  - duplicate submit returns the same receipt.

Run:

```bash
python -B examples/narrative_kernel/demo.py
python -B examples/narrative_kernel/test_narrative.py
python -B tests/test_narrative_kernel_example.py
```

Evidence: the reference-kernel example test passes 26/26; the target tree's
`tests/run_all.py` passed 240/240 (HYGIENE logs/saves/pyc/artifacts = 0).
These are regression results, not a public benchmark.

### 4.1 What 0.4.0-alpha adds beyond the reference kernel

- `anchor / local` place rules: new rooms cannot silently become a top-level
  anchor; places carry a parent/scope where known.
- screenwriter/import contract for `initial_place`; missing or empty required
  fields trigger a retry and fail-open is not used for opening creation.
- three intent routes (normal / acquire / move) with current-round intent
  prefixes; intent is not treated as a completed fact.
- memory pipeline experiments: atomic fact extraction, query-slot ranking,
  evidence IDs, a citation gate, controlled extractive fallback, and recent-
  three-round referent resolution with clarification when ambiguous.
- information states with `source`, `cause_template`, `cause_bindings`,
  `player_knows_source`, and `E#` evidence; player-facing views withhold
  undisclosed causes.
- These remain experimental/alpha capabilities; `fact_link` is not built and
  the full S0–S7 pipeline is not claimed complete.

## 5. What this is not

- Not a complete S0–S7 engine. The 0.4.0-alpha COC reference engine is now part
  of the open-source package, but some production tools still have generation-
  time write paths and an incomplete owner/transaction migration; these remain
  known issues, not solved by the reference kernel.
- The reference kernel is in-memory and not a persistence/transaction
  implementation; the COC engine has session storage, but crash recovery,
  multi-process concurrency, and migration are not claimed complete.
- The reference-kernel demo uses a deterministic fake LLM. The 0.4.0-alpha
  engine has internal real-model runs, but no public multi-model benchmark or
  independent effect-size study.
- Not "lossless": LLM re-rendering can lose or alter information. We claim
  **traceable and evidence-bound**, not lossless. Original text/revision
  storage must not silently lose data.
- Not a mathematical theory. "Narrative Coordinates" is a systems pattern;
  `傅里叶`/dual-domain language is not used as a claim of novelty.
- Not a finished standard. Protocol 0.1.0 is experimental; SemVer rules apply.

## 6. Relation to other approaches

| Approach | What it helps | What it does not provide by itself |
|---|---|---|
| Long context | More history in prompt | Stable provenance or protection against rewrite |
| RAG / vector retrieval | Finds relevant passages | A revision/anchor coordinate or commit authority |
| Event sourcing | Append-only state history | Narrative quote/span evidence tied to text revisions |
| Provenance models (e.g. W3C PROV, inspiration only) | Records entities/activities/agents | The game-specific proposal/decision/commit contract |
| Tool-calling agent frameworks | Structured actions | A distinction between candidate and committed fact |

The contribution is the **combination**: immutable text revisions, explicit
anchors, a proposal/decision/commit lifecycle, and a single commit port.
These are design principles, not a claim of academic novelty.

## 7. Protocol and versioning

- Protocol: **Narrative Kernel Protocol 0.1.0**, versioned by SemVer.
- Version is exported by the kernel (`PROTOCOL_VERSION`) and stored in every
  `CommitReceipt`.
- `0.x` is unstable; a consumer pins the version it was built for.
- Within `0.1.x`, required fields and invariants stay stable; add optional
  fields only. A breaking change increments MAJOR.
- Unknown optional fields may be ignored; a missing required field or unknown
  major version must be rejected.
- The transport primitives and the coordinate objects are versioned together
  but remain conceptually separate.
- `request_ai_output` is an experimental helper, not a completed closed loop.

## 8. Evaluation plan

This architecture should be judged on *reproducible invariants*, not on a
subjective "story quality" score:

- anchor survival / staleness after text rewrite;
- evidence grounding (quote/span) and refusal of no-evidence writes;
- proposal/decision/commit idempotency and atomic rejection;
- cross-session isolation;
- explicit supersession after contradiction;
- later: multi-session persistence, concurrency, and real-model integration.

The current baseline is 26 reference-kernel assertions and 240 target-tree
tests (plus 2 example tests: 242). A public benchmark with multiple tasks,
models, repetitions, and independent scoring is future work, not a claimed
result.

## 9. Open-source boundaries

Public:

- this architecture note;
- the kernel protocol;
- the small reference kernel and tests;
- the COC engine `0.4.0-alpha` source (the r3 release candidate), with its
  known issues and experimental-feature labels; the GitHub Actions workflow
  includes `ubuntu-latest`, but no remote run is claimed yet;
- the primitive transport demo (`examples/minimal_kernel`);
- known limitations and failure cases.

Private / later:

- the full internal constitution and judgment methodology;
- private prompts, thresholds, evaluation data, raw long-run transcripts, and
  internal failure logs;
- companion persona/memory/rhythm material; the open-source package only keeps
  a companion interface placeholder.

Open source here means *publish the architecture, a verifiable reference
kernel, and the COC reference engine with explicit known issues*, while
keeping the internal constitution, private evaluation data, and companion
product out of the source release.

## 10. Roadmap

- **v0.1 (reference kernel):** in-memory narrative kernel; protocol 0.1.0;
  fake-LLM demo; invariant tests.
- **v0.3 (this revision):** baseline update for the current open-source
  candidate, 494 files (240/240 tests; §7.1 matrix);
  protocol unchanged. Persistence/concurrency work remains separate from the
  reference kernel.
- **next (planned):** full S0–S7 pipeline (narrative gate, evidence gate,
  conflict/retroactive decision, renderer context from anchors), stronger
  public evaluation, and persistence/concurrency beyond the reference kernel.
- **v1.0:** only after external validation, stable schema/versioning, and a
  public evaluation protocol.

## 11. Call for collaboration

The strongest next contributions are:

1. an independent implementation of `TextRevision` ↔ `TextAnchor` ↔
   `CommitReceipt` in another language or engine;
2. a corpus of rewrite/contradiction/stale-anchor cases;
3. a public-test harness comparing RAG/long-context baseline against anchored
   state;
4. an audit of whether the invariants are sufficient for long-running games.

Please do not cite this as a proven standard. Cite it as an experimental
architecture proposal with a reference kernel.

---

**Canonical short description:**

> A narrative engine in which the current narrative is a time-limited input
> and the committed state is a durable ledger: AI proposes candidate meaning,
> text revisions and quote anchors preserve provenance, and only a validated,
> evidence-backed commit can create authoritative state. The program holds
> write authority and provenance; it does not decide semantic truth.

---

*Related files: `examples/narrative_kernel/README.md`,
`examples/narrative_kernel/PROTOCOL.md`, `examples/narrative_kernel/model.py`,
`examples/minimal_kernel/`, `docs/ARCHITECTURE.md`, `docs/PROTOCOL.md`.*
