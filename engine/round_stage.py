# -*- coding: utf-8 -*-
"""Stage + StageRegistry：相位内钩子的显式调度骨架。

## 背景与目标

game_loop 的四个相位钩子原先只有一个 dict：`_stage_hooks[phase] = [{"hook","order"}]`，
执行器每次排序后逐个调。每接一个新机制（门禁/严格提交/骰子/回检……）就往
process_round 里再插一段 if/else、或往这个匿名 list 里再塞一个 dict——调度点分散、
没有名字，也没法在测试里按 id 断言。

本文件把它收成显式注册表：

  Stage(id, phase, order, fn)      一个可执行单元（不可变）
  StageRegistry.add(stage)         登记（追加；不改已有项）
  StageRegistry.for_phase(phase)   该相位执行序：按 (order, 注册序) 稳定排序
  StageRegistry.phases()           已登记相位，按首次登记序

Stage 化之后，后续只把钩子注册成 Stage，主干只问 registry.for_phase(phase)，
不必再改 process_round 的结构（后续 Stage 化可在 registry
上加，不改主干 if/else）。

## 归属与依赖

纯核心件（engine/）：零 coc / 其他实例 import，不与 game_loop 形成循环——
game_loop 单向 import 本文件，本文件不 import game_loop，也不在顶层 import
config（开关读取放 stage_registry_enabled()，运行期读、可 patch）。

## 开关与「行为逐字不变」

`config.COC_STAGE_REGISTRY`（env COC_STAGE_REGISTRY，缺省 1）：

  · 0（回退）→ game_loop._run_stage_hooks 走旧的 `_stage_hooks` 列表，
               与旧路径逐字等价（=0 回退旧路径，非默认路径）；
  · 1（缺省）→ 改从 `StageRegistry.for_phase()` 取。

两态共用同一批 hook 对象、同一排序键 (order, 注册序)，故执行顺序、yield 事件、
异常 trace 文本一致；game_loop.__init__ 把既有 `_stage_hooks` 条目包装登记，
add_stage_hook 之后双写，两源始终同步（开关只换取值来源，不换内容）。

## 语义细节

· add() 只追加，不覆盖、不去重；同 id 允许（id 是调试名，不是唯一键）。
· for_phase() 每次返回新 list；Stage 不可变，列表可交给调用方随意持有/切片。
· 同 order 的次级键 = 注册序（等价于旧执行器对 list 的 enumerate 稳定排序）。
· fn 协议沿用 _run_stage_hooks：async generator 逐事件 yield；普通 async 函数
  纯副作用；fn 异常由执行器 trace(hook_error) 后跳过——本层不做 try/except，
  也不在 add 期验证可调用性（保持旧 add_stage_hook 的宽松语义：非 callable
  会在执行期走同一条 trace 降级路径）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


def stage_registry_enabled() -> bool:
    """COC_STAGE_REGISTRY=1（缺省）→ _run_stage_hooks 从 StageRegistry 取；
    0（回退）→ 旧 `_stage_hooks` 列表（行为逐字不变）。

    运行期读 config（测试可直接 patch config.COC_STAGE_REGISTRY），
    config 属性缺失按 0 处理（旧 config 兼容）。
    """
    import config
    return bool(getattr(config, "COC_STAGE_REGISTRY", False))


@dataclass(frozen=True)
class Stage:
    """一个相位内可执行单元（不可变；id 是调试名，phase/order/fn 是执行事实）。"""

    id: str
    phase: str
    order: float
    fn: Callable[..., Any]

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"Stage: id 必须是非空字符串（得到 {self.id!r}）")
        if not isinstance(self.phase, str) or not self.phase:
            raise ValueError(f"Stage: phase 必须是非空字符串（得到 {self.phase!r}）")
        # order 归一到 float：与旧 add_stage_hook 的 float(order) 同款，
        # 保证 0 与 0.0 同键、int/float 混排不炸。
        object.__setattr__(self, "order", float(self.order))


class StageRegistry:
    """相位 → Stage 列表的注册表；for_phase 返回 (order, 注册序) 稳定序。"""

    def __init__(self) -> None:
        self._stages: list[Stage] = []
        self._phase_seq: dict[str, int] = {}

    def add(self, stage: Stage) -> None:
        """追加登记（不覆盖、不去重；同 order 由列表位置做次级键）。"""
        if not isinstance(stage, Stage):
            raise TypeError(f"StageRegistry.add 只接受 Stage（得到 {type(stage).__name__}）")
        self._phase_seq.setdefault(stage.phase, len(self._phase_seq))
        self._stages.append(stage)

    def for_phase(self, phase: str) -> list[Stage]:
        """该相位的执行序：按 (order, 注册序) 稳定排序；未登记返回 []（新 list）。"""
        _pairs = [(i, st) for i, st in enumerate(self._stages) if st.phase == phase]
        _pairs.sort(key=lambda _x: (_x[1].order, _x[0]))
        return [st for _, st in _pairs]

    def phases(self) -> list[str]:
        """已登记相位，按首次登记序（同 dict 插入序语义）。"""
        return list(self._phase_seq.keys())

    def __repr__(self) -> str:  # 调试用；不参与协议
        return f"StageRegistry(phases={self.phases()!r}, stages={len(self._stages)})"
