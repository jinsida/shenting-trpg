"""三态提交：draft → validate → commit / rollback；非法写拒绝且状态不变。"""
from dataclasses import dataclass, field
from state_store import StateStoreError


class CommitRejected(Exception):
    pass

@dataclass
class Draft:
    changes: list = field(default_factory=list)
    note: str = ""
    discarded: bool = False


class CommitEngine:
    def __init__(self, state):
        self.state = state
    def draft(self, changes, note=""):
        return Draft(changes=list(changes), note=note)
    def validate(self, draft):
        """只读校验：不写状态。"""
        errors = []
        for entity_id, key, value in draft.changes:
            try:
                self.state.check_field(entity_id, key, value)
            except StateStoreError as exc:
                errors.append(str(exc))
        return errors
    def commit(self, draft):
        if draft.discarded:
            raise CommitRejected("草稿已作废")
        errors = self.validate(draft)
        if errors:
            raise CommitRejected("; ".join(errors))
        for entity_id, key, value in draft.changes:
            self.state.set_field(entity_id, key, value)
        return True
    def rollback(self, draft):
        draft.discarded = True
