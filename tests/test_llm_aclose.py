# -*- coding: utf-8 -*-
"""LLMClient.aclose 幂等关闭测试（2026-12-11）。

验证（约定 §做 3，不改网络）：
  1. fake `_client` 的 `aclose` 被调用一次，关闭后引用置空；
  2. 二次 `aclose` 幂等（已关闭不再调用）；
  3. Mock（`_client=None`）调用不抛；
  4. 只有同步 `close` 的客户端同样被调用（兼容同步返回）；
  5. 关闭抛异常被吞掉、不向上抛。

运行：``python -B tests/test_llm_aclose.py``
只依赖 engine.llm_client（不装配引擎、不联网、不写存档/日志）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.llm_client import LLMClient  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class FakeAsyncClient:
    """真实 AsyncOpenAI（3.x）形态：异步 aclose。"""

    def __init__(self) -> None:
        self.aclose_calls = 0

    async def aclose(self) -> None:
        self.aclose_calls += 1


class FakeSyncCloseClient:
    """只有同步 close（兼容同步返回）。"""

    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class FakeRaisingClient:
    """关闭必抛：aclose 失败必须被吞掉。"""

    def __init__(self) -> None:
        self.aclose_calls = 0

    async def aclose(self) -> None:
        self.aclose_calls += 1
        raise RuntimeError("fake close failure")


def make_client(fake) -> LLMClient:
    """绕开真实构造（不建 AsyncOpenAI/不联网），只注入 fake `_client`。"""
    client = LLMClient.__new__(LLMClient)
    client._client = fake
    return client


def test_async_aclose_and_idempotent() -> None:
    fake = FakeAsyncClient()
    client = make_client(fake)
    asyncio.run(client.aclose())
    check("fake 客户端 aclose 被调用一次", fake.aclose_calls == 1,
          f"calls={fake.aclose_calls}")
    check("关闭后 _client 置空", client._client is None,
          repr(client._client))
    asyncio.run(client.aclose())
    check("二次 aclose 幂等（不再调用）", fake.aclose_calls == 1,
          f"calls={fake.aclose_calls}")


def test_mock_none_no_raise() -> None:
    client = make_client(None)
    try:
        asyncio.run(client.aclose())
    except Exception as e:  # noqa: BLE001 - 本测试就是断言不抛
        check("Mock（_client=None）调用不抛", False, f"{type(e).__name__}: {e}")
        return
    check("Mock（_client=None）调用不抛", True)


def test_sync_close_compatible() -> None:
    fake = FakeSyncCloseClient()
    client = make_client(fake)
    asyncio.run(client.aclose())
    check("仅有同步 close 时同样被调用", fake.close_calls == 1,
          f"calls={fake.close_calls}")
    check("同步 close 后 _client 置空", client._client is None,
          repr(client._client))


def test_close_failure_swallowed() -> None:
    fake = FakeRaisingClient()
    client = make_client(fake)
    try:
        asyncio.run(client.aclose())
    except Exception as e:  # noqa: BLE001 - 关闭失败不得向上抛
        check("关闭异常被吞掉", False, f"{type(e).__name__}: {e}")
        return
    check("关闭异常被吞掉", True)
    check("异常后 _client 仍置空（幂等收尾）", client._client is None,
          repr(client._client))
    asyncio.run(client.aclose())
    check("异常后二次调用不再触碰 fake", fake.aclose_calls == 1,
          f"calls={fake.aclose_calls}")


def main() -> int:
    print("LLMClient.aclose：")
    test_async_aclose_and_idempotent()
    test_mock_none_no_raise()
    test_sync_close_compatible()
    test_close_failure_swallowed()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
