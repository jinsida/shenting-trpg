# -*- coding: utf-8 -*-
"""伴侣实例数据层 —— COC-only 公开包的占位实现。

``from companion import instances`` 必须能通过；本 stub 仅为外部接线占位，
本包 ``main.py`` 不 import 本模块。任何属性访问（注册表 CRUD / 校验 / 目录）
都只在伴侣独立实现中存在。
"""

_ERROR = "companion implementation not included"


def __getattr__(name):
    """模块级兜底：import 可过，调用时才抛。"""
    raise RuntimeError(_ERROR)
