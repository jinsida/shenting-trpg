# -*- coding: utf-8 -*-
"""ProviderRegistry：Engine 实例注入口的注册表。

## 为什么有这件东西

EngineAssembly 是 dataclass：每接一个新机制（dice_offer / attr_gate /
strict_commit …）就要加一个字段、改一次 dataclass、所有自建 assembly 的
构造签名跟着变。本注册表把「实例注入口」从「字段名」解耦成「字符串名 +
对象」——新机制只需 register 一次，不改 dataclass。

## 语义与所有权

  · 中性容器（归核心 engine/）：零实例知识——不 import coc / 其他实例，
    不判断 provider 类型（duck-type 消费在 Engine 侧）。故本文件不会造成
    engine→coc 反向依赖，也不与 EngineAssembly/Engine 形成循环
    （两者都不 import 本文件；只有 coc/assembly 正向 import）。
  · 同一实例纪律：coc/assembly.build_default_assembly
    在 overrides 生效后按**最终字段值**登记——registry[name] 与
    assembly.<name> 是同一个对象（`is` 成立），开关 0/1 切换只换取值来源，
    不换对象。
  · 开关 `config.COC_PROVIDER_REGISTRY`（env COC_PROVIDER_REGISTRY，
    缺省 1 = registry 路径；=0 回退旧字段路径）。读取放在本模块
    registry_enabled()：单点、运行期读取（测试可 patch
    config.COC_PROVIDER_REGISTRY，无需重启），与
    coc/strict_commit.enabled() 同款纪律。

## API（仅四个方法）

  register(name, obj, order=0)  登记/覆盖；同名后写覆盖前写
  get(name) -> obj | None       取（未登记 = None，不抛）
  require(name) -> obj          取（未登记 = KeyError，早爆装配错误）
  names() -> list[str]          已登记名，按 (order, 注册序) 稳定排序

order 现在是排序提示（names() 用），不参与 Engine 取值——为后续
「按序装配/调度」同类需求留位（同 stage_hooks 的 order 语义）。

## 范围

  · 不迁移其他 assembly 字段；Engine 只在取
    dice_offer/attr_gate/strict_commit 三处消费本注册表。
"""
from __future__ import annotations

from typing import Any, Optional


def registry_enabled() -> bool:
    """COC_PROVIDER_REGISTRY=1（缺省）→ Engine 从 registry 取 provider；
    0（回退）→ 旧字段路径（行为逐字不变）。

    运行期读 config（测试可直接 patch config.COC_PROVIDER_REGISTRY），
    config 属性缺失按 0 处理（旧 config 兼容）。
    """
    import config
    return bool(getattr(config, "COC_PROVIDER_REGISTRY", False))


class ProviderRegistry:
    """Engine 实例注入口注册表（name → 对象；同名覆盖；order 定序列）。"""

    def __init__(self) -> None:
        # name → (order, 注册序, obj)。注册序做同 order 的稳定次级键。
        self._items: dict[str, tuple[float, int, Any]] = {}
        self._seq = 0

    def register(self, name: str, obj: Any, order: float = 0) -> None:
        """登记（或覆盖）一个 provider。

        · name 必须是非空字符串（防拼错静默登记）；
        · obj 不允许 None（None ≡ 未登记，登记 None 等于没登记，易致静默漏配）；
        · 同名后写覆盖前写；
        · order 越大 names() 排越后；同 order 按注册序。
        """
        if not isinstance(name, str) or not name:
            raise ValueError(f"ProviderRegistry.register: name 必须是非空字符串（得到 {name!r}）")
        if obj is None:
            raise ValueError(f"ProviderRegistry.register: {name!r} 的 obj 不能是 None"
                             "（None ≡ 未登记；不要用 None 表达「暂时没有」）")
        self._seq += 1
        self._items[name] = (float(order), self._seq, obj)

    def get(self, name: str) -> Optional[Any]:
        """按名取；未登记返回 None（不抛——调用方用 None 表达「无此机制」）。"""
        _ent = self._items.get(name)
        return None if _ent is None else _ent[2]

    def require(self, name: str) -> Any:
        """按名取；未登记抛 KeyError（装配期早爆，不留消费期 AttributeError）。"""
        _ent = self._items.get(name)
        if _ent is None:
            raise KeyError(f"ProviderRegistry: 未登记 provider {name!r}"
                           f"（已登记：{self.names()}）")
        return _ent[2]

    def names(self) -> list[str]:
        """已登记名列表：按 (order, 注册序) 稳定排序。"""
        return [n for n, _ in sorted(self._items.items(),
                                     key=lambda kv: (kv[1][0], kv[1][1]))]

    def __repr__(self) -> str:  # 调试用；不参与协议
        return f"ProviderRegistry({self.names()})"
