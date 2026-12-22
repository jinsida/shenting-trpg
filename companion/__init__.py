# -*- coding: utf-8 -*-
"""COC-only 公开包的伴侣入口占位。

本包**不包含**伴侣（companion/）真实实现，只保留契约入口：
import 本包/本包各 stub 不会失败；任何真正构造或调用伴侣的路径都会抛
``RuntimeError("companion implementation not included")``。

伴侣线是独立实现，契约见 ``companion/INTERFACE.md``。
"""

COMPANION_AVAILABLE = False
