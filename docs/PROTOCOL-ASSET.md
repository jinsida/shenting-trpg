# Protocol Asset · Version Notes

**Status: draft / open-source preparation**  
Date: 2026-12

This note separates the project's two protocol artifacts so they are not
confused or silently merged.

## 1. Two protocol artifacts

| Artifact | File | Current label | Scope |
|---|---|---|---|
| Engine communication protocol | `docs/PROTOCOL.md` | `v1.0-draft` | Module ↔ AI primitives (`inject_context`, `inject_hidden_instruction`, `register_tool`, `validate_ai_output`, plus `request_ai_output` as experimental helper), wall rules, tool schema |
| Narrative Kernel Protocol | `examples/narrative_kernel/PROTOCOL.md` | `0.1.0` | `TextRevision`, `TextAnchor`, `Proposal`, `Decision`, `CommitReceipt`; proposal/decision/commit lifecycle |

The engine protocol is **not** the narrative-coordinate protocol. The former
describes transport and module boundaries; the latter describes text
coordinates and commit semantics. A public release should label them
separately.

The old label `v1.0-draft` on the engine protocol does not imply a stable
public standard. It is an internal draft; for open-source release the label
should be clarified as draft / experimental or renamed to a `0.x` line.

## 2. Current protocol asset

- Name: **Narrative Kernel Protocol**
- Current version: **0.1.0**
- SemVer: `MAJOR.MINOR.PATCH`
- `0.x`: experimental; no long-term compatibility promise
- Required fields and invariants are preserved within `0.1.x`; add optional
  fields only
- Breaking changes increment `MAJOR`
- Every `CommitReceipt` carries the protocol version
- Unknown optional fields may be ignored; missing required fields or unknown
  major versions must be rejected
- `request_ai_output` remains an experimental helper, not a completed
  closed-loop claim

The protocol file is part of the public asset; the reference kernel is its
executable evidence.

## 3. Versioning rules

- **PATCH**: wording, typo, documentation clarification, test-only fix; no
  object/signature/invariant change.
- **MINOR**: additive fields/objects/proposal kinds; no silent relaxation of
  an existing invariant; document migration notes.
- **MAJOR**: breaking required fields, operations, or invariants; provide a
  migration note.
- Each release records: version, date, changed files, new/changed fields,
  compatibility impact, test evidence.
- A consumer pins the version it targets and checks the version field in
  receipts/envelopes.
- A future public `1.0` requires: reference kernel, persistence/concurrency
  story, public invariants, and external validation; not just passing tests.

## 4. Proposed release ingredients

For a public protocol release, include:

1. this architecture note (`docs/NARRATIVE-COORDINATES.md`);
2. object/operation specification;
3. version + compatibility section;
4. JSON-schema-like field tables or machine-readable schema (future);
5. executable conformance fixtures (`test_narrative.py`, example demo);
6. changelog;
7. license;
8. known limitations and non-goals.

Not public initially:

- full internal constitution / judgment methodology;
- private prompts, thresholds, evaluation data, internal failure logs;
- full production COC engine until generation-time write transactions and
  owner isolation are addressed.

## 5. License / asset treatment (recommendation)

- Code and executable fixtures: repository code license (e.g. Apache-2.0 or
  MIT; choose one and use SPDX identifier).
- Specification/documentation: a documentation license (e.g. CC BY 4.0) can
  be used separately, if the project wants the prose to be reusable.
- Do not use a license as a technical claim. License choices should be final
  before public release.

## 6. Open questions to settle before calling it an asset

- Is the engine protocol (`v1.0-draft`) a public artifact or internal?
- Should the protocol version live in a single envelope field
  (`protocol_version`) or be split into transport version and object-schema
  version?
- Do we publish a machine-readable schema in 0.1.0, or only field tables?
- How long is a protocol line supported after a new major version?
- Who owns / approves protocol changes in the public repo?

Until these are decided, the asset is labeled **experimental draft 0.1.0**,
not a standard.
