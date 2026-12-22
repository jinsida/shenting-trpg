"""Executable walkthrough of Narrative Kernel v0.1.0.

No real LLM, no API key, no network.  A tiny FakeLLM only proposes
candidates; the kernel decides whether evidence is sufficient and is the
only place where state is written.
"""

from __future__ import annotations

import sys

from model import AnchorNotActive, NoEvidence, NarrativeKernel, PROTOCOL_VERSION


def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr even on a legacy Windows code page."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


class FakeLLM:
    """Deterministic stand-in for a model that proposes candidates."""

    def propose_bone_association(self) -> dict:
        # "the dry thing" in the source text is proposed to mean "that bone".
        return {
            "kind": "fact",
            "payload": {"key": "dry_thing", "value": "那截骨头"},
        }

    def propose_without_evidence(self) -> dict:
        return {
            "kind": "fact",
            "payload": {"key": "bone_origin", "value": "unknown"},
        }


def main() -> int:
    _configure_utf8_stdio()
    print(f"narrative-kernel v{PROTOCOL_VERSION} demo")
    kernel = NarrativeKernel()
    fake_llm = FakeLLM()

    original = "桌上放着一截干枯的东西，在灯下泛着灰白。"
    revision = kernel.add_revision(
        session="demo", round=1, kind="scene", text=original
    )
    print(f"[1] revision {revision.revision_id} added: {revision.text}")

    old_anchor = kernel.create_anchor(revision.revision_id, "干枯的东西")
    print(
        f"[2] anchor {old_anchor.anchor_id} ({old_anchor.status}) "
        f"span={old_anchor.source_span} quote={old_anchor.quote!r}"
    )

    candidate = fake_llm.propose_bone_association()
    proposal = kernel.propose(
        session="demo",
        round=1,
        kind=candidate["kind"],
        payload=candidate["payload"],
        evidence_anchor_ids=[old_anchor.anchor_id],
    )
    print(
        f"[3] fake LLM proposed {proposal.id} "
        f"({proposal.payload['key']}={proposal.payload['value']!r}); "
        f"status={proposal.status}; state={dict(kernel.state)}"
    )

    decision = kernel.decide(
        proposal.id, "accepted", "anchor '干枯的东西' supports '那截骨头'"
    )
    print(
        f"[4] decision {decision.id}: {decision.status} "
        f"({decision.reason}); state still {dict(kernel.state)}"
    )

    receipt = kernel.commit(
        proposal.id, idempotency_key="demo-bone-1", actor="demo-kernel"
    )
    print(
        f"[5] commit receipt {receipt.id}: writes={list(receipt.writes)} "
        f"evidence={list(receipt.evidence)}; state={dict(kernel.state)}"
    )

    duplicate = kernel.commit(
        proposal.id, idempotency_key="demo-bone-1", actor="demo-kernel"
    )
    assert duplicate == receipt
    print(
        f"[6] duplicate submit returned the same receipt {duplicate.id}; "
        f"state={dict(kernel.state)}"
    )

    rewritten = "桌上那截骨头被挪到了窗边，灯下空了一片。"
    new_revision = kernel.add_revision(
        session="demo", round=1, kind="scene", text=rewritten
    )
    stale_anchor = kernel.get_anchor(old_anchor.anchor_id)
    print(
        f"[7] text rewritten to revision {new_revision.revision_id}: "
        f"old anchor {stale_anchor.anchor_id} -> {stale_anchor.status}"
    )
    try:
        kernel.resolve_anchor(old_anchor.anchor_id)
    except AnchorNotActive as exc:
        print(f"    resolving the old anchor is refused: {type(exc).__name__}: {exc}")

    new_anchor = kernel.create_anchor(new_revision.revision_id, "那截骨头")
    print(
        f"[8] new anchor {new_anchor.anchor_id} ({new_anchor.status}) "
        f"span={new_anchor.source_span} quote={new_anchor.quote!r}"
    )

    no_evidence = fake_llm.propose_without_evidence()
    no_evidence_proposal = kernel.propose(
        session="demo",
        round=1,
        kind=no_evidence["kind"],
        payload=no_evidence["payload"],
        evidence_anchor_ids=(),
    )
    kernel.decide(
        no_evidence_proposal.id,
        "accepted",
        "fake LLM insists, but there is no evidence",
    )
    try:
        kernel.commit(
            no_evidence_proposal.id,
            idempotency_key="demo-no-evidence",
            actor="demo-kernel",
        )
    except NoEvidence as exc:
        print(
            f"[9] no-evidence candidate {no_evidence_proposal.id} rejected at commit: "
            f"{type(exc).__name__}: {exc}"
        )
    else:  # pragma: no cover - defensive: the kernel must reject this
        raise AssertionError("kernel accepted a commit with no evidence")

    assert dict(kernel.state) == {"dry_thing": "那截骨头"}
    print(f"[10] final state unchanged after rejection: {dict(kernel.state)}")
    print("DEMO OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
