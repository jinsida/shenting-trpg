# -*- coding: utf-8 -*-
"""伴侣人设构造 —— COC-only 公开包的占位实现。

``from companion.persona import persona_from_entry`` 必须能通过；本 stub 仅为
外部接线占位，本包 ``main.py`` 不 import 本模块。人设数据与组合体只在伴侣
独立实现中提供。
"""

_ERROR = "companion implementation not included"


def persona_from_entry(*args, **kwargs):
    """注册表条目 → persona（未包含实现）。"""
    raise RuntimeError(_ERROR)


def build_persona(*args, **kwargs):
    """构造 persona 组合体（未包含实现）。"""
    raise RuntimeError(_ERROR)
