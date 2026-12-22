# -*- coding: utf-8 -*-
"""伴侣 Web 装配入口 —— COC-only 公开包的占位实现。

真实 ``build_companion_engine`` 在伴侣独立实现里（多挂载件 + 人设组合体）。
本包只给入口：调用即抛明确 RuntimeError，不返回半成品引擎。
"""

_ERROR = "companion implementation not included"


def build_companion_engine(*args, **kwargs):
    """伴侣引擎工厂（未包含实现）。"""
    raise RuntimeError(_ERROR)


def __getattr__(name):
    """其余伴侣 Web 辅助函数同样只在独立实现中提供。"""
    raise RuntimeError(_ERROR)
