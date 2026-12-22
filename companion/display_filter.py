# -*- coding: utf-8 -*-
"""显示层系统痕迹剥离 —— COC-only 公开包的占位实现。

伴侣真实实现里的同名单源会剥离 [内心]/【情绪】等系统痕迹；本包不含伴侣，
因此这里**原样返回**（只做 str 归一，保持调用方拿到的永远是字符串）。
"""


def strip_sys_traces(text):
    """原样返回（仅 str 归一）。"""
    return str(text or "")


def strip_sys_traces_raw(text):
    """原样返回（仅 str 归一；流式增量安全版同义）。"""
    return str(text or "")
