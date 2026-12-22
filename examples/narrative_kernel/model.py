"""Narrative Kernel v0.1.0.

A tiny, dependency-free "narrative coordinate" kernel:

    TextRevision -> TextAnchor -> Proposal -> Decision -> CommitReceipt

It is deliberately *not* a full game engine. It only demonstrates the
separation between immutable source text, evidence anchors, AI proposals,
human/program decisions, and the single write port that turns an accepted
proposal into committed state.

Run ``test_narrative.py`` or ``demo.py`` for executable examples.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from types import MappingProxyType
from typing import Any, Iterable, Mapping

PROTOCOL_VERSION = "0.1.0"

# Anchor lifecycle.
ACTIVE = "active"
STALE = "stale"
SUPERSEDED = "superseded"
ANCHOR_STATUSES = (ACTIVE, STALE, SUPERSEDED)

# Proposal / decision lifecycle.
PENDING = "pending"
ACCEPTED = "accepted"
REJECTED = "rejected"
DEFERRED = "deferred"
COMMITTED = "committed"
PROPOSAL_STATUSES = (PENDING, ACCEPTED, REJECTED, DEFERRED, COMMITTED)
DECISION_OUTCOMES = (ACCEPTED, REJECTED, DEFERRED)

# v0.1.0 supports one proposal kind. The protocol may add more later.
SUPPORTED_PROPOSAL_KINDS = ("fact",)


class KernelError(Exception):
    """Base class for every rejection raised by the kernel."""


class InvalidRevision(KernelError):
    pass


class RevisionNotFound(KernelError):
    pass


class RevisionExists(KernelError):
    pass


class InvalidAnchor(KernelError):
    pass


class AnchorNotFound(KernelError):
    pass


class AnchorNotActive(KernelError):
    pass


class RevisionNotCurrent(KernelError):
    pass


class InvalidProposal(KernelError):
    pass


class InvalidPayload(KernelError):
    pass


class ProposalNotFound(KernelError):
    pass


class ProposalExists(KernelError):
    pass


class ProposalNotPending(KernelError):
    pass


class ProposalNotAccepted(KernelError):
    pass


class AlreadyCommitted(KernelError):
    pass


class NoEvidence(KernelError):
    pass


class EvidenceNotFound(KernelError):
    pass


class EvidenceNotActive(KernelError):
    pass


class EvidenceSessionMismatch(KernelError):
    pass


class InvalidDecision(KernelError):
    pass


class InvalidCommit(KernelError):
    pass


class IdempotencyConflict(KernelError):
    pass


# --------------------------------------------------------------------------- helpers


def _text_hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _freeze(value: Any) -> Any:
    """Return a structurally immutable copy for payloads and committed values."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(v) for v in value)
    return value


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_text(value: Any, name: str, exc: type[KernelError] = KernelError) -> None:
    if not isinstance(value, str) or not value.strip():
        raise exc(f"{name} must be a non-empty string")


def _require_round(value: Any, exc: type[KernelError] = KernelError) -> None:
    if not _is_int(value) or value < 0:
        raise exc("round must be a non-negative integer")


def _normalize_span(span: Any, exc: type[KernelError] = InvalidAnchor) -> tuple[int, int]:
    if isinstance(span, (str, bytes)) or not isinstance(span, (tuple, list)):
        raise exc("source_span must be a (start, end) pair")
    if len(span) != 2:
        raise exc("source_span must contain exactly two integers")
    start, end = span
    if not _is_int(start) or not _is_int(end):
        raise exc("source_span values must be integers")
    if start < 0 or end <= start:
        raise exc("source_span must satisfy 0 <= start < end")
    return start, end


# --------------------------------------------------------------------------- objects


@dataclass(frozen=True)
class TextRevision:
    """An immutable version of a piece of text.

    ``hash`` is the SHA-256 hex digest of ``text.encode("utf-8")``.  If it is
    omitted when the object is built, it is derived; if supplied, it must
    match the text.
    """

    revision_id: str
    session: str
    round: int
    kind: str
    text: str
    quote: str = ""
    hash: str = ""

    def __post_init__(self) -> None:
        _require_text(self.revision_id, "revision_id", ValueError)
        _require_text(self.session, "session", ValueError)
        _require_round(self.round, ValueError)
        _require_text(self.kind, "kind", ValueError)
        _require_text(self.text, "text", ValueError)
        if not isinstance(self.quote, str):
            raise ValueError("quote must be a string")
        if not isinstance(self.hash, str):
            raise ValueError("hash must be a string")
        expected = _text_hash(self.text)
        if not self.hash:
            object.__setattr__(self, "hash", expected)
        elif self.hash != expected:
            raise ValueError("hash does not match text")


@dataclass(frozen=True)
class TextAnchor:
    """A quote plus span pointing into one immutable revision."""

    anchor_id: str
    session: str
    round: int
    revision: str
    quote: str
    source_span: tuple[int, int]
    status: str = ACTIVE

    def __post_init__(self) -> None:
        _require_text(self.anchor_id, "anchor_id", ValueError)
        _require_text(self.session, "session", ValueError)
        _require_round(self.round, ValueError)
        _require_text(self.revision, "revision", ValueError)
        _require_text(self.quote, "quote", ValueError)
        _require_text(self.status, "status", ValueError)
        if self.status not in ANCHOR_STATUSES:
            raise ValueError(f"unsupported anchor status: {self.status!r}")
        span = _normalize_span(self.source_span, ValueError)
        object.__setattr__(self, "source_span", span)

    @property
    def revision_id(self) -> str:
        """Convenience alias for ``revision``."""
        return self.revision


@dataclass(frozen=True)
class Proposal:
    """A pending candidate for a change. It is never a fact by itself."""

    id: str
    session: str
    round: int
    kind: str
    payload: Mapping[str, Any]
    evidence_anchor_ids: tuple[str, ...]
    status: str = PENDING

    def __post_init__(self) -> None:
        _require_text(self.id, "id", ValueError)
        _require_text(self.session, "session", ValueError)
        _require_round(self.round, ValueError)
        _require_text(self.kind, "kind", ValueError)
        if not isinstance(self.payload, Mapping):
            raise ValueError("payload must be a mapping")
        object.__setattr__(self, "payload", _freeze(self.payload))
        evidence = self.evidence_anchor_ids
        if isinstance(evidence, (str, bytes)):
            raise ValueError("evidence_anchor_ids must be a sequence of ids")
        try:
            evidence = tuple(evidence)
        except TypeError as exc:
            raise ValueError("evidence_anchor_ids must be a sequence of ids") from exc
        for anchor_id in evidence:
            _require_text(anchor_id, "evidence anchor id", ValueError)
        object.__setattr__(self, "evidence_anchor_ids", evidence)
        _require_text(self.status, "status", ValueError)
        if self.status not in PROPOSAL_STATUSES:
            raise ValueError(f"unsupported proposal status: {self.status!r}")


@dataclass(frozen=True)
class Decision:
    """An adjudication of a proposal: accepted, rejected, or deferred."""

    id: str
    proposal_id: str
    status: str
    reason: str

    def __post_init__(self) -> None:
        _require_text(self.id, "id", ValueError)
        _require_text(self.proposal_id, "proposal_id", ValueError)
        _require_text(self.status, "status", ValueError)
        _require_text(self.reason, "reason", ValueError)
        if self.status not in DECISION_OUTCOMES:
            raise ValueError(f"unsupported decision status: {self.status!r}")


@dataclass(frozen=True)
class CommitReceipt:
    """Proof that one accepted proposal was committed exactly once."""

    id: str
    proposal_id: str
    writes: tuple[tuple[str, Any], ...]
    evidence: tuple[str, ...]
    idempotency_key: str
    actor: str
    protocol_version: str = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _require_text(self.id, "id", ValueError)
        _require_text(self.proposal_id, "proposal_id", ValueError)
        _require_text(self.idempotency_key, "idempotency_key", ValueError)
        _require_text(self.actor, "actor", ValueError)
        _require_text(self.protocol_version, "protocol_version", ValueError)

        writes = self.writes
        if isinstance(writes, (str, bytes)) or not isinstance(writes, (tuple, list)):
            raise ValueError("writes must be a sequence of (key, value) pairs")
        normalized_writes = []
        for item in writes:
            if isinstance(item, (str, bytes)) or not isinstance(item, (tuple, list)):
                raise ValueError("each write must be a (key, value) pair")
            if len(item) != 2:
                raise ValueError("each write must contain exactly key and value")
            key, value = item
            _require_text(key, "write key", ValueError)
            normalized_writes.append((key, _freeze(value)))
        object.__setattr__(self, "writes", tuple(normalized_writes))

        evidence = self.evidence
        if isinstance(evidence, (str, bytes)):
            raise ValueError("evidence must be a sequence of anchor ids")
        try:
            evidence = tuple(evidence)
        except TypeError as exc:
            raise ValueError("evidence must be a sequence of anchor ids") from exc
        for anchor_id in evidence:
            _require_text(anchor_id, "evidence anchor id", ValueError)
        object.__setattr__(self, "evidence", evidence)


# --------------------------------------------------------------------------- kernel


class NarrativeKernel:
    """Single-writer kernel for narrative coordinates and committed state.

    State changes happen only in :meth:`commit`.  Every validation is done
    before the new state is swapped in, so a rejected commit leaves the state
    (and the proposal status, and the receipt set) untouched.
    """

    protocol_version = PROTOCOL_VERSION

    def __init__(self) -> None:
        self._revisions: dict[str, TextRevision] = {}
        self._latest: dict[tuple[str, int, str], str] = {}
        self._anchors: dict[str, TextAnchor] = {}
        self._proposals: dict[str, Proposal] = {}
        self._decisions: dict[str, Decision] = {}
        self._decision_ids: set[str] = set()
        self._receipts: dict[str, CommitReceipt] = {}
        self._receipts_by_key: dict[str, CommitReceipt] = {}
        self._state: dict[str, Any] = {}
        self._seq = {
            "revision": 0,
            "anchor": 0,
            "proposal": 0,
            "decision": 0,
            "receipt": 0,
        }

    # ------------------------------------------------------------ read views

    @property
    def state(self) -> Mapping[str, Any]:
        """A read-only snapshot of committed state."""
        return MappingProxyType(dict(self._state))

    @property
    def revisions(self) -> Mapping[str, TextRevision]:
        return MappingProxyType(dict(self._revisions))

    @property
    def anchors(self) -> Mapping[str, TextAnchor]:
        return MappingProxyType(dict(self._anchors))

    @property
    def proposals(self) -> Mapping[str, Proposal]:
        return MappingProxyType(dict(self._proposals))

    @property
    def receipts(self) -> Mapping[str, CommitReceipt]:
        return MappingProxyType(dict(self._receipts))

    def get_revision(self, revision_id: str) -> TextRevision:
        revision = self._revisions.get(revision_id)
        if revision is None:
            raise RevisionNotFound(f"revision not found: {revision_id!r}")
        return revision

    def get_anchor(self, anchor_id: str) -> TextAnchor:
        anchor = self._anchors.get(anchor_id)
        if anchor is None:
            raise AnchorNotFound(f"anchor not found: {anchor_id!r}")
        return anchor

    def get_proposal(self, proposal_id: str) -> Proposal:
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise ProposalNotFound(f"proposal not found: {proposal_id!r}")
        return proposal

    def get_decision(self, proposal_id: str) -> Decision:
        decision = self._decisions.get(proposal_id)
        if decision is None:
            raise KernelError(f"no decision for proposal: {proposal_id!r}")
        return decision

    def get_receipt(self, receipt_id: str) -> CommitReceipt:
        receipt = self._receipts.get(receipt_id)
        if receipt is None:
            raise KernelError(f"receipt not found: {receipt_id!r}")
        return receipt

    def find_receipt(self, idempotency_key: str) -> CommitReceipt | None:
        """Return the receipt previously recorded for ``idempotency_key``."""
        return self._receipts_by_key.get(idempotency_key)

    def current_revision(
        self, session: str, round: int, kind: str
    ) -> TextRevision | None:
        revision_id = self._latest.get((session, round, kind))
        if revision_id is None:
            return None
        return self._revisions[revision_id]

    # ------------------------------------------------------------ internals

    def _next_id(self, prefix: str, counter: str, taken: Iterable[str]) -> str:
        taken_set = set(taken)
        while True:
            self._seq[counter] += 1
            candidate = f"{prefix}-{self._seq[counter]:04d}"
            if candidate not in taken_set:
                return candidate

    # ------------------------------------------------------------ operations

    def add_revision(
        self,
        session: str,
        round: int,
        kind: str,
        text: str,
        quote: str = "",
        revision_id: str | None = None,
    ) -> TextRevision:
        """Add an immutable text revision and stale older anchors at this coordinate.

        A coordinate is ``(session, round, kind)``.  Adding a new revision at a
        coordinate marks active anchors of older revisions at the same
        coordinate as ``stale``; anchors at other coordinates are untouched.
        """
        _require_text(session, "session", InvalidRevision)
        _require_round(round, InvalidRevision)
        _require_text(kind, "kind", InvalidRevision)
        _require_text(text, "text", InvalidRevision)
        if not isinstance(quote, str):
            raise InvalidRevision("quote must be a string")
        if revision_id is None:
            revision_id = self._next_id(
                "rev", "revision", self._revisions.keys()
            )
        else:
            _require_text(revision_id, "revision_id", InvalidRevision)
            if revision_id in self._revisions:
                raise RevisionExists(f"revision already exists: {revision_id!r}")

        revision = TextRevision(
            revision_id=revision_id,
            session=session,
            round=round,
            kind=kind,
            text=text,
            quote=quote,
            hash=_text_hash(text),
        )
        coordinate = (session, round, kind)
        staled = []
        for anchor_id, anchor in self._anchors.items():
            if anchor.status != ACTIVE or anchor.revision == revision_id:
                continue
            old = self._revisions.get(anchor.revision)
            if old is not None and (old.session, old.round, old.kind) == coordinate:
                staled.append(anchor_id)

        # No validation can fail after this point.
        for anchor_id in staled:
            self._anchors[anchor_id] = replace(
                self._anchors[anchor_id], status=STALE
            )
        self._revisions[revision_id] = revision
        self._latest[coordinate] = revision_id
        return revision

    def create_anchor(
        self,
        revision_id: str,
        quote: str,
        span: tuple[int, int] | None = None,
        anchor_id: str | None = None,
    ) -> TextAnchor:
        """Create an active anchor for ``quote`` inside the current revision."""
        revision = self._revisions.get(revision_id)
        if revision is None:
            raise RevisionNotFound(f"revision not found: {revision_id!r}")
        _require_text(quote, "quote", InvalidAnchor)
        coordinate = (revision.session, revision.round, revision.kind)
        if self._latest.get(coordinate) != revision_id:
            raise RevisionNotCurrent(
                f"revision {revision_id!r} is not current at its coordinate"
            )

        if span is None:
            start = revision.text.find(quote)
            if start < 0:
                raise InvalidAnchor("quote does not occur in revision text")
            resolved_span = (start, start + len(quote))
        else:
            resolved_span = _normalize_span(span)
            start, end = resolved_span
            if end > len(revision.text):
                raise InvalidAnchor("source_span is outside revision text")
            if revision.text[start:end] != quote:
                raise InvalidAnchor("revision text at source_span does not equal quote")

        if anchor_id is None:
            anchor_id = self._next_id("anc", "anchor", self._anchors.keys())
        else:
            _require_text(anchor_id, "anchor_id", InvalidAnchor)
            if anchor_id in self._anchors:
                raise InvalidAnchor(f"anchor already exists: {anchor_id!r}")

        anchor = TextAnchor(
            anchor_id=anchor_id,
            session=revision.session,
            round=revision.round,
            revision=revision_id,
            quote=quote,
            source_span=resolved_span,
            status=ACTIVE,
        )
        self._anchors[anchor_id] = anchor
        return anchor

    def propose(
        self,
        session: str,
        round: int,
        kind: str,
        payload: Mapping[str, Any],
        evidence_anchor_ids: Iterable[str] = (),
        proposal_id: str | None = None,
    ) -> Proposal:
        """Record a pending proposal. This does not write committed state."""
        _require_text(session, "session", InvalidProposal)
        _require_round(round, InvalidProposal)
        _require_text(kind, "kind", InvalidProposal)
        if kind not in SUPPORTED_PROPOSAL_KINDS:
            raise InvalidPayload(
                f"unsupported proposal kind {kind!r}; supported: "
                f"{', '.join(SUPPORTED_PROPOSAL_KINDS)}"
            )
        if not isinstance(payload, Mapping):
            raise InvalidPayload("payload must be a mapping")
        if "key" not in payload or "value" not in payload:
            raise InvalidPayload("fact payload requires 'key' and 'value'")
        _require_text(payload["key"], "payload key", InvalidPayload)

        if isinstance(evidence_anchor_ids, (str, bytes)):
            raise InvalidProposal("evidence_anchor_ids must be a sequence of ids")
        try:
            evidence = tuple(evidence_anchor_ids)
        except TypeError as exc:
            raise InvalidProposal(
                "evidence_anchor_ids must be a sequence of ids"
            ) from exc
        for anchor_id in evidence:
            _require_text(anchor_id, "evidence anchor id", InvalidProposal)
            anchor = self._anchors.get(anchor_id)
            if anchor is None:
                raise EvidenceNotFound(f"evidence anchor not found: {anchor_id!r}")
            if anchor.session != session:
                raise EvidenceSessionMismatch(
                    f"evidence anchor {anchor_id!r} belongs to another session"
                )

        if proposal_id is None:
            proposal_id = self._next_id(
                "prop", "proposal", self._proposals.keys()
            )
        else:
            _require_text(proposal_id, "proposal_id", InvalidProposal)
            if proposal_id in self._proposals:
                raise ProposalExists(f"proposal already exists: {proposal_id!r}")

        proposal = Proposal(
            id=proposal_id,
            session=session,
            round=round,
            kind=kind,
            payload=payload,
            evidence_anchor_ids=evidence,
            status=PENDING,
        )
        self._proposals[proposal_id] = proposal
        return proposal

    def decide(
        self, proposal_id: str, status: str, reason: str
    ) -> Decision:
        """Adjudicate a pending proposal. Only pending proposals can be decided."""
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise ProposalNotFound(f"proposal not found: {proposal_id!r}")
        if not isinstance(status, str) or status not in DECISION_OUTCOMES:
            raise InvalidDecision(
                f"decision status must be one of: {', '.join(DECISION_OUTCOMES)}"
            )
        _require_text(reason, "reason", InvalidDecision)
        if proposal.status != PENDING:
            raise ProposalNotPending(
                f"proposal {proposal_id!r} is already {proposal.status!r}"
            )

        decision_id = self._next_id("dec", "decision", self._decision_ids)
        decision = Decision(
            id=decision_id,
            proposal_id=proposal_id,
            status=status,
            reason=reason,
        )
        self._decision_ids.add(decision_id)
        self._decisions[proposal_id] = decision
        self._proposals[proposal_id] = replace(proposal, status=status)
        return decision

    def commit(
        self, proposal_id: str, idempotency_key: str, actor: str
    ) -> CommitReceipt:
        """The only operation that writes committed state.

        Preconditions: the proposal was accepted, has at least one evidence
        anchor, and every evidence anchor is active, belongs to the same
        session, and still matches its revision text.  On success the state
        swap and receipt creation happen together after all validation.
        Repeating the same idempotency key for the same proposal returns the
        original receipt without writing again.
        """
        _require_text(proposal_id, "proposal_id", InvalidCommit)
        _require_text(idempotency_key, "idempotency_key", InvalidCommit)
        _require_text(actor, "actor", InvalidCommit)

        existing = self._receipts_by_key.get(idempotency_key)
        if existing is not None:
            if existing.proposal_id != proposal_id:
                raise IdempotencyConflict(
                    f"idempotency key {idempotency_key!r} already belongs to "
                    f"proposal {existing.proposal_id!r}"
                )
            return existing

        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise ProposalNotFound(f"proposal not found: {proposal_id!r}")
        if proposal.status == COMMITTED:
            raise AlreadyCommitted(
                f"proposal {proposal_id!r} was already committed under another key"
            )
        if proposal.status != ACCEPTED:
            raise ProposalNotAccepted(
                f"proposal {proposal_id!r} is {proposal.status!r}; "
                "only accepted proposals can be committed"
            )

        if not proposal.evidence_anchor_ids:
            raise NoEvidence("proposal has no evidence anchors; nothing may be written")

        for anchor_id in proposal.evidence_anchor_ids:
            anchor = self._anchors.get(anchor_id)
            if anchor is None:
                raise EvidenceNotFound(f"evidence anchor not found: {anchor_id!r}")
            if anchor.status != ACTIVE:
                raise EvidenceNotActive(
                    f"evidence anchor {anchor_id!r} is {anchor.status!r}"
                )
            if anchor.session != proposal.session:
                raise EvidenceSessionMismatch(
                    f"evidence anchor {anchor_id!r} belongs to another session"
                )
            revision = self._revisions.get(anchor.revision)
            if revision is None:
                raise EvidenceNotActive(
                    f"evidence anchor {anchor_id!r} references a missing revision"
                )
            coordinate = (revision.session, revision.round, revision.kind)
            if self._latest.get(coordinate) != revision.revision_id:
                raise EvidenceNotActive(
                    f"evidence anchor {anchor_id!r} references a non-current revision"
                )
            start, end = anchor.source_span
            if end > len(revision.text) or revision.text[start:end] != anchor.quote:
                raise EvidenceNotActive(
                    f"evidence anchor {anchor_id!r} no longer matches revision text"
                )

        payload = proposal.payload
        if "key" not in payload or "value" not in payload:
            raise InvalidPayload("fact payload requires 'key' and 'value'")
        write_key = payload["key"]
        _require_text(write_key, "payload key", InvalidPayload)
        writes = ((write_key, _freeze(payload["value"])),)

        receipt_id = self._next_id("rcpt", "receipt", self._receipts.keys())
        receipt = CommitReceipt(
            id=receipt_id,
            proposal_id=proposal_id,
            writes=writes,
            evidence=proposal.evidence_anchor_ids,
            idempotency_key=idempotency_key,
            actor=actor,
        )

        # All validation passed. Swap in the new state and bookkeeping once.
        new_state = dict(self._state)
        for key, value in writes:
            new_state[key] = value
        self._state = new_state
        self._proposals[proposal_id] = replace(proposal, status=COMMITTED)
        self._receipts[receipt_id] = receipt
        self._receipts_by_key[idempotency_key] = receipt
        return receipt

    def resolve_anchor(self, anchor_id: str) -> TextAnchor:
        """Return an active anchor after re-checking its quote and span.

        Raises :class:`AnchorNotActive` for stale/superseded anchors and
        :class:`InvalidAnchor` if the referenced text no longer matches.
        """
        anchor = self._anchors.get(anchor_id)
        if anchor is None:
            raise AnchorNotFound(f"anchor not found: {anchor_id!r}")
        if anchor.status != ACTIVE:
            raise AnchorNotActive(
                f"anchor {anchor_id!r} is {anchor.status!r}, not active"
            )
        revision = self._revisions.get(anchor.revision)
        if revision is None:
            raise AnchorNotActive(
                f"anchor {anchor_id!r} references a missing revision"
            )
        coordinate = (revision.session, revision.round, revision.kind)
        if self._latest.get(coordinate) != revision.revision_id:
            raise AnchorNotActive(
                f"anchor {anchor_id!r} references a non-current revision"
            )
        start, end = anchor.source_span
        if end > len(revision.text) or revision.text[start:end] != anchor.quote:
            raise InvalidAnchor(
                f"anchor {anchor_id!r} no longer matches revision text"
            )
        return anchor

    def mark_stale(self, anchor_id: str) -> TextAnchor:
        """Mark an active anchor stale. Already-stale anchors are returned as-is."""
        anchor = self._anchors.get(anchor_id)
        if anchor is None:
            raise AnchorNotFound(f"anchor not found: {anchor_id!r}")
        if anchor.status == STALE:
            return anchor
        if anchor.status == SUPERSEDED:
            raise AnchorNotActive(
                f"anchor {anchor_id!r} is superseded and cannot become stale"
            )
        updated = replace(anchor, status=STALE)
        self._anchors[anchor_id] = updated
        return updated

    def supersede(self, anchor_id: str, successor_id: str) -> TextAnchor:
        """Replace an active anchor with another active anchor in the same session."""
        anchor = self._anchors.get(anchor_id)
        if anchor is None:
            raise AnchorNotFound(f"anchor not found: {anchor_id!r}")
        successor = self._anchors.get(successor_id)
        if successor is None:
            raise AnchorNotFound(f"anchor not found: {successor_id!r}")
        if anchor_id == successor_id:
            raise InvalidAnchor("an anchor cannot supersede itself")
        if anchor.status != ACTIVE:
            raise AnchorNotActive(
                f"anchor {anchor_id!r} is {anchor.status!r}, not active"
            )
        if successor.status != ACTIVE:
            raise AnchorNotActive(
                f"successor {successor_id!r} is {successor.status!r}, not active"
            )
        if anchor.session != successor.session:
            raise InvalidAnchor("supersession must stay within one session")
        updated = replace(anchor, status=SUPERSEDED)
        self._anchors[anchor_id] = updated
        return updated


__all__ = [
    "PROTOCOL_VERSION",
    "ACTIVE",
    "STALE",
    "SUPERSEDED",
    "ANCHOR_STATUSES",
    "PENDING",
    "ACCEPTED",
    "REJECTED",
    "DEFERRED",
    "COMMITTED",
    "PROPOSAL_STATUSES",
    "DECISION_OUTCOMES",
    "SUPPORTED_PROPOSAL_KINDS",
    "KernelError",
    "InvalidRevision",
    "RevisionNotFound",
    "RevisionExists",
    "InvalidAnchor",
    "AnchorNotFound",
    "AnchorNotActive",
    "RevisionNotCurrent",
    "InvalidProposal",
    "InvalidPayload",
    "ProposalNotFound",
    "ProposalExists",
    "ProposalNotPending",
    "ProposalNotAccepted",
    "AlreadyCommitted",
    "NoEvidence",
    "EvidenceNotFound",
    "EvidenceNotActive",
    "EvidenceSessionMismatch",
    "InvalidDecision",
    "InvalidCommit",
    "IdempotencyConflict",
    "TextRevision",
    "TextAnchor",
    "Proposal",
    "Decision",
    "CommitReceipt",
    "NarrativeKernel",
]
