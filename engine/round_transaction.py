# -*- coding: utf-8 -*-
"""轮级状态事务

职责
----
在生成期（工具循环 + strict 对账工具写入）开始前取一次 StateStore 快照：
  · 生成期工具写 state 直接落在同一个 StateStore 上，后续工具/读取方立即可见；
  · 正常提交 = 丢弃快照，保留生成期写入；
  · strict 冲突/stash/明确失败 = 用快照恢复，回滚生成期写入。

为什么不用 ``StateStore.transaction()`` 直接包住整段生成期：
  · transaction() 不支持嵌套，而工具 handler（如 HP/物品 apply）内部自带
    ``with state.transaction():``；外层再开事务会让嵌套直接抛 StateStoreError；
  · 整轮 restore 会误删不属于生成期的状态——strict stash（draft）、骰子
    pending、以及生成期前后由其他阶段写入的状态。
因此本模块只复用 ``StateStore.snapshot()/restore()`` 这对既有接口，不新增
第二套 state 写口；回滚时把「非生成期但必须保留」的 typed_data 子项从当前
状态合并回快照，再一次性 restore（仍是唯一恢复入口）。

依据
----
· 分工原则：程序只负责「这一轮生成期写入算不算数」的客观原子边界，不判断
  叙事内容、不改工具语义；
· 开关法：无新开关，删除本模块与调用点即退场（state 行为回到逐字旧路径）；
· 开关法/剃刀：不新增写口、不新增后台/配置，只复用已有 snapshot/restore；
· 有序度：回滚只发生在明确不提交/失败的边界，异常原样向上抛由引擎收尾。
"""
from __future__ import annotations

from .state_store import StateStore

# 回滚时从当前态保留的 typed_data 子表：骰子 pending/resolved/handoff
# 属于交棒结果，不是本轮生成期业务写入；strict 冲突暂存时不能丢。
_PRESERVE_TABLES = ("dice_check",)
_STRICT_TYPE = "strict_commit"
_STRICT_DRAFT_KEY = "draft"


class RoundStateTransaction:
    """生成期状态事务：快照 → 提交（丢弃快照）/ 回滚（恢复 + 保留项）。"""

    def __init__(self, state: StateStore) -> None:
        self.state = state
        self._before = state.snapshot()
        self._active = True

    @property
    def active(self) -> bool:
        return self._active

    def commit(self) -> None:
        """成功提交：生成期写入已直接生效，这里只丢弃进入前快照。"""
        self._active = False
        self._before = None

    def rollback(self) -> bool:
        """回滚生成期写入；返回是否真的执行了回滚（重复调用幂等）。

        保留：
          · typed_data["dice_check"] 整表（pending/resolved/handoff）；
          · typed_data["strict_commit"]["draft"]（非空时；strict stash）。
        其余状态（实体/计数器/标签/事件/审计/typed_data 其他表）恢复到
        进入事务前的快照。
        """
        if not self._active:
            return False
        current = self.state.snapshot()
        snap = self._before
        cur_typed = current.get("typed_data") or {}
        snap_typed = snap.setdefault("typed_data", {})
        for _name in _PRESERVE_TABLES:
            if _name in cur_typed:
                snap_typed[_name] = cur_typed[_name]
        _cur_sc = cur_typed.get(_STRICT_TYPE)
        if isinstance(_cur_sc, dict) and _cur_sc.get(_STRICT_DRAFT_KEY):
            _base_sc = snap_typed.get(_STRICT_TYPE)
            _merged = dict(_base_sc) if isinstance(_base_sc, dict) else {}
            _merged[_STRICT_DRAFT_KEY] = _cur_sc[_STRICT_DRAFT_KEY]
            snap_typed[_STRICT_TYPE] = _merged
        self.state.restore(snap)
        self._active = False
        self._before = None
        return True
