# -*- coding: utf-8 -*-
"""文件系统小工具

**问题背景**：
`shutil.rmtree(path, ignore_errors=True)` 在 Windows 下会**静默吞掉**「目录仍被占用」
的失败——目录残留，且没有任何痕迹，排查时也毫无线索。

**做法**：带重试的删除，失败时**记录日志而非静默**。
Windows 下文件句柄释放有延迟，单次 rmtree 常因占用失败；短间隔重试可覆盖绝大多数情形。
"""
from __future__ import annotations

import logging
import os
import shutil
import time

_log = logging.getLogger("shenting.fsutil")

DEFAULT_ATTEMPTS = 5
DEFAULT_DELAY = 0.08   # 秒；退避 = delay * (i+1)


def rmtree_retry(path, attempts: int = DEFAULT_ATTEMPTS, delay: float = DEFAULT_DELAY,
                 logger=None) -> bool:
    """删除目录（带重试）。返回 True=已删净 / False=仍失败（**已记日志，不静默**）。

    · 路径不存在 → 直接 True
    · 每次失败后按 delay*(i+1) 退避重试
    · 重试耗尽后再尽力删一次；若目录仍在，记 warning 并返回 False
    """
    lg = logger or _log
    p = str(path)
    if not p or not os.path.exists(p):
        return True

    last_err = None
    for i in range(max(1, int(attempts))):
        try:
            shutil.rmtree(p)
            return True
        except FileNotFoundError:
            return True
        except OSError as e:      # Windows 上是 PermissionError（WinError 32/5）
            last_err = e
            time.sleep(delay * (i + 1))

    # 重试耗尽：尽力而为一次，但无论成败都要留痕
    try:
        shutil.rmtree(p, ignore_errors=True)
    except Exception:             # noqa: BLE001 —— 这里只为留痕，不改变返回值语义
        pass

    if os.path.exists(p):
        lg.warning("[fsutil] rmtree 重试 %d 次后仍失败，目录残留：%s（末次错误：%r）",
                   attempts, p, last_err)
        return False
    return True
