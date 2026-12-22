"""Self-testing assertions for Narrative Kernel v0.1.0.

Run from any directory:
    python -B examples/narrative_kernel/test_narrative.py

Exit code 0 means every assertion passed.
"""

from __future__ import annotations

import sys
from dataclasses import FrozenInstanceError
from hashlib import sha256

from model import (
    PROTOCOL_VERSION,
    AlreadyCommitted,
    AnchorNotActive,
    EvidenceNotActive,
    EvidenceSessionMismatch,
    IdempotencyConflict,
    InvalidAnchor,
    InvalidPayload,
    NarrativeKernel,
    NoEvidence,
    ProposalNotAccepted,
    RevisionExists,
)

RESULTS: list[tuple[str, bool, str]] = []


def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr even on a legacy Windows code page."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


TEXT = "桌上放着一截干枯的东西，在灯下泛着灰白。"
REWRITTEN = "桌上那截骨头被挪到了窗边，灯下空了一片。"
QUOTE = "干枯的东西"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def rejected(expected, fn, *args, **kwargs) -> tuple[bool, str]:
    try:
        fn(*args, **kwargs)
    except expected as exc:
        return True, f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # wrong exception type is also a failure
        return False, f"wrong exception {type(exc).__name__}: {exc}"
    return False, "no exception was raised"


def make_scene(kernel: NarrativeKernel):
    revision = kernel.add_revision("s1", 1, "scene", TEXT)
    anchor = kernel.create_anchor(revision.revision_id, QUOTE)
    return revision, anchor


def main() -> int:
    _configure_utf8_stdio()
    print("narrative-kernel self-test:")

    # ---- objects and revision validation
    kernel = NarrativeKernel()
    revision = kernel.add_revision("s1", 1, "scene", TEXT)

    try:
        revision.text = "edited"  # type: ignore[misc]
        mutable = False
    except FrozenInstanceError:
        mutable = True
    check("TextRevision is immutable", mutable)

    expected_hash = sha256(TEXT.encode("utf-8")).hexdigest()
    check(
        "TextRevision hash is SHA-256 of the UTF-8 text",
        revision.hash == expected_hash and len(revision.hash) == 64,
        f"hash={revision.hash!r}",
    )

    ok, detail = rejected(
        RevisionExists,
        kernel.add_revision,
        "s1",
        1,
        "scene",
        "other text",
        revision_id=revision.revision_id,
    )
    check("duplicate revision id is rejected", ok, detail)

    ok, detail = rejected(
        InvalidAnchor, kernel.create_anchor, revision.revision_id, "不存在的句子"
    )
    check("anchor rejects a quote absent from the text", ok, detail)

    ok, detail = rejected(
        InvalidAnchor,
        kernel.create_anchor,
        revision.revision_id,
        QUOTE,
        span=(0, 4),
    )
    check("anchor rejects a span that does not match the quote", ok, detail)

    ok, detail = rejected(
        InvalidAnchor,
        kernel.create_anchor,
        revision.revision_id,
        QUOTE,
        span=(0, len(TEXT) + 5),
    )
    check("anchor rejects an out-of-range span", ok, detail)

    anchor = kernel.create_anchor(revision.revision_id, QUOTE)
    start, end = anchor.source_span
    check(
        "valid anchor stores the exact quote, span, and active status",
        anchor.status == "active"
        and anchor.revision == revision.revision_id
        and anchor.quote == QUOTE
        and revision.text[start:end] == QUOTE
        and kernel.resolve_anchor(anchor.anchor_id) == anchor,
    )

    # ---- proposal is not a fact; pending/accepted do not write
    proposal = kernel.propose(
        "s1",
        1,
        "fact",
        {"key": "dry_thing", "value": "那截骨头"},
        [anchor.anchor_id],
    )
    check(
        "pending proposal does not write committed state",
        proposal.status == "pending" and dict(kernel.state) == {},
        f"status={proposal.status!r} state={dict(kernel.state)}",
    )

    try:
        proposal.payload["key"] = "hack"  # type: ignore[index]
        payload_frozen = False
    except TypeError:
        payload_frozen = True
    check("proposal payload is immutable", payload_frozen)

    ok, detail = rejected(
        ProposalNotAccepted, kernel.commit, proposal.id, "key-pending", "tester"
    )
    check(
        "pending proposal cannot be committed",
        ok and dict(kernel.state) == {} and len(kernel.receipts) == 0,
        detail,
    )

    decision = kernel.decide(proposal.id, "accepted", "the anchor supports 那截骨头")
    check(
        "accepted decision is recorded but still not a fact",
        decision.status == "accepted"
        and kernel.get_proposal(proposal.id).status == "accepted"
        and dict(kernel.state) == {},
    )

    receipt = kernel.commit(proposal.id, "key-1", "tester")
    check(
        "commit writes the fact and returns a receipt",
        dict(kernel.state) == {"dry_thing": "那截骨头"}
        and receipt.proposal_id == proposal.id
        and receipt.writes == (("dry_thing", "那截骨头"),)
        and receipt.evidence == (anchor.anchor_id,)
        and receipt.idempotency_key == "key-1"
        and receipt.actor == "tester"
        and receipt.protocol_version == PROTOCOL_VERSION,
        f"receipt={receipt}",
    )

    again = kernel.commit(proposal.id, "key-1", "tester")
    check(
        "duplicate submit with the same key is idempotent",
        again == receipt
        and len(kernel.receipts) == 1
        and dict(kernel.state) == {"dry_thing": "那截骨头"},
    )

    # ---- rejected decision: no receipt, no state change
    rejected_kernel = NarrativeKernel()
    rejected_revision, rejected_anchor = make_scene(rejected_kernel)
    rejected_proposal = rejected_kernel.propose(
        "s1",
        1,
        "fact",
        {"key": "dry_thing", "value": "那截骨头"},
        [rejected_anchor.anchor_id],
    )
    rejected_decision = rejected_kernel.decide(
        rejected_proposal.id, "rejected", "not enough evidence"
    )
    ok, detail = rejected(
        ProposalNotAccepted,
        rejected_kernel.commit,
        rejected_proposal.id,
        "key-rejected",
        "tester",
    )
    check(
        "rejected proposal leaves state and receipts unchanged",
        rejected_decision.status == "rejected"
        and ok
        and dict(rejected_kernel.state) == {}
        and len(rejected_kernel.receipts) == 0,
        detail,
    )

    # ---- no evidence: even an accepted proposal cannot write
    no_evidence_kernel = NarrativeKernel()
    no_evidence_kernel.add_revision("s1", 1, "scene", TEXT)
    no_evidence_proposal = no_evidence_kernel.propose(
        "s1",
        1,
        "fact",
        {"key": "bone_origin", "value": "unknown"},
        evidence_anchor_ids=(),
    )
    no_evidence_kernel.decide(no_evidence_proposal.id, "accepted", "claimed without proof")
    ok, detail = rejected(
        NoEvidence,
        no_evidence_kernel.commit,
        no_evidence_proposal.id,
        "key-no-evidence",
        "tester",
    )
    check(
        "accepted proposal without evidence cannot write",
        ok
        and dict(no_evidence_kernel.state) == {}
        and len(no_evidence_kernel.receipts) == 0
        and no_evidence_kernel.get_proposal(no_evidence_proposal.id).status == "accepted",
        detail,
    )

    # ---- rewriting the same coordinate stales old anchors
    kernel.add_revision("s1", 1, "scene", REWRITTEN)
    stale_anchor = kernel.get_anchor(anchor.anchor_id)
    check(
        "rewriting the same coordinate marks the old anchor stale",
        stale_anchor.status == "stale"
        and kernel.get_revision(revision.revision_id).text == TEXT,
        f"status={stale_anchor.status!r}",
    )
    ok, detail = rejected(
        AnchorNotActive, kernel.resolve_anchor, anchor.anchor_id
    )
    check("stale anchor cannot be resolved", ok, detail)

    new_anchor = kernel.create_anchor(kernel.current_revision("s1", 1, "scene").revision_id, "那截骨头")
    check(
        "a new revision accepts a fresh anchor",
        new_anchor.status == "active" and new_anchor.quote == "那截骨头",
    )

    # ---- stale evidence: commit rejected with no half-write
    half_kernel = NarrativeKernel()
    half_revision, half_anchor = make_scene(half_kernel)
    first = half_kernel.propose(
        "s1", 1, "fact", {"key": "existing", "value": "kept"}, [half_anchor.anchor_id]
    )
    half_kernel.decide(first.id, "accepted", "supported")
    half_kernel.commit(first.id, "half-key-1", "tester")

    second = half_kernel.propose(
        "s1",
        1,
        "fact",
        {"key": "second", "value": "must-not-appear"},
        [half_anchor.anchor_id],
    )
    half_kernel.decide(second.id, "accepted", "supported at decision time")
    half_kernel.add_revision("s1", 1, "scene", "新的正文，没有旧引文。")
    ok, detail = rejected(
        EvidenceNotActive, half_kernel.commit, second.id, "half-key-2", "tester"
    )
    check(
        "stale evidence rejects commit without a half-write",
        ok
        and dict(half_kernel.state) == {"existing": "kept"}
        and len(half_kernel.receipts) == 1
        and half_kernel.get_proposal(second.id).status == "accepted",
        f"{detail}; state={dict(half_kernel.state)}",
    )

    # ---- idempotency key binding and committed proposal protection
    idem_kernel = NarrativeKernel()
    idem_revision, idem_anchor = make_scene(idem_kernel)
    proposal_a = idem_kernel.propose(
        "s1", 1, "fact", {"key": "a", "value": "A"}, [idem_anchor.anchor_id]
    )
    idem_kernel.decide(proposal_a.id, "accepted", "ok")
    idem_kernel.commit(proposal_a.id, "shared-key", "tester")

    proposal_b = idem_kernel.propose(
        "s1", 1, "fact", {"key": "b", "value": "B"}, [idem_anchor.anchor_id]
    )
    idem_kernel.decide(proposal_b.id, "accepted", "ok")
    ok, detail = rejected(
        IdempotencyConflict,
        idem_kernel.commit,
        proposal_b.id,
        "shared-key",
        "tester",
    )
    check(
        "an idempotency key cannot be reused by another proposal",
        ok
        and dict(idem_kernel.state) == {"a": "A"}
        and len(idem_kernel.receipts) == 1
        and idem_kernel.get_proposal(proposal_b.id).status == "accepted",
        detail,
    )

    ok, detail = rejected(
        AlreadyCommitted,
        idem_kernel.commit,
        proposal_a.id,
        "a-brand-new-key",
        "tester",
    )
    check(
        "a committed proposal cannot commit again under a new key",
        ok and len(idem_kernel.receipts) == 1,
        detail,
    )

    # ---- supersede and mark_stale
    life_kernel = NarrativeKernel()
    life_revision = life_kernel.add_revision(
        "s1", 1, "scene", TEXT + " 旁边还有那截骨头。"
    )
    old = life_kernel.create_anchor(life_revision.revision_id, QUOTE)
    successor = life_kernel.create_anchor(life_revision.revision_id, "那截骨头")
    superseded = life_kernel.supersede(old.anchor_id, successor.anchor_id)
    ok, detail = rejected(AnchorNotActive, life_kernel.resolve_anchor, old.anchor_id)
    check(
        "superseded anchor becomes inactive and cannot resolve",
        superseded.status == "superseded"
        and life_kernel.get_anchor(successor.anchor_id).status == "active"
        and ok,
        detail,
    )

    old_evidence = life_kernel.propose(
        "s1", 1, "fact", {"key": "old", "value": "no"}, [old.anchor_id]
    )
    life_kernel.decide(old_evidence.id, "accepted", "claimed")
    ok, detail = rejected(
        EvidenceNotActive,
        life_kernel.commit,
        old_evidence.id,
        "life-key",
        "tester",
    )
    check(
        "superseded anchor is rejected as evidence",
        ok and dict(life_kernel.state) == {} and len(life_kernel.receipts) == 0,
        detail,
    )

    stale_kernel = NarrativeKernel()
    stale_revision, stale_target = make_scene(stale_kernel)
    first_stale = stale_kernel.mark_stale(stale_target.anchor_id)
    second_stale = stale_kernel.mark_stale(stale_target.anchor_id)
    ok, detail = rejected(
        AnchorNotActive, stale_kernel.resolve_anchor, stale_target.anchor_id
    )
    check(
        "mark_stale is idempotent and blocks resolution",
        first_stale.status == "stale"
        and second_stale.status == "stale"
        and ok,
        detail,
    )

    # ---- input validation leaves no partial objects
    validation_kernel = NarrativeKernel()
    ok, detail = rejected(
        InvalidPayload,
        validation_kernel.propose,
        "s1",
        1,
        "fact",
        {"key": "only-key"},
        (),
    )
    check(
        "invalid payload is rejected before a proposal is stored",
        ok and len(validation_kernel.proposals) == 0,
        detail,
    )

    cross_kernel = NarrativeKernel()
    cross_revision, cross_anchor = make_scene(cross_kernel)
    ok, detail = rejected(
        EvidenceSessionMismatch,
        cross_kernel.propose,
        "s2",
        1,
        "fact",
        {"key": "x", "value": "y"},
        [cross_anchor.anchor_id],
    )
    check(
        "evidence from another session is rejected",
        ok and len(cross_kernel.proposals) == 0,
        detail,
    )

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
