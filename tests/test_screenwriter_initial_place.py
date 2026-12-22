# -*- coding: utf-8 -*-
"""编剧 initial_place 契约测试。

覆盖：
  1. BACKGROUND_SCHEMA：required 含 initial_place；string / minLength=1 / maxLength=60；
  2. 提示词（_BACKGROUND_SYSTEM / render_background_prompt）要求 initial_place，
     说明它是开场 PC 具体初始地点，与 region 区分；
  3. _mock_background 补 initial_place（值等于 mock region）；
  4. 缺/空 initial_place → produce_background 现有校验失败 → 重试 1 次；
     第二次合法成功；两次都缺 → BackgroundIntegrationError（重试次数/错误类不变）；
  5. seed_initial_scene 优先 card.initial_place；缺失/空回退 card.region /
     module_config.region；旧夹具只有 region 仍兼容。

运行：``python -X utf8 -B tests/test_screenwriter_initial_place.py``
边界（不做）：不改记忆召回/FactChain/地点分类/anchor/临时藏身/scene_graph 初始图投影；
不跑 100；不打包；不写目标树。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许内存/临时目录产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_scan, screenwriter as sw  # noqa: E402
from coc.character_setup import CharacterSetup  # noqa: E402
from engine.errors import BackgroundIntegrationError  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _valid_card(**overrides) -> dict:
    card = {
        "era": "（test）1920年代",
        "region": "（test）美国东海岸",
        "initial_place": "（test）阿卡姆调查员事务所",
        "tone": {"primary": "常规", "secondary": "诡异"},
        "world_setting": "（test）普通表象下潜藏诡异。",
    }
    card.update(overrides)
    return card


def _missing_initial_place() -> dict:
    card = _valid_card()
    card.pop("initial_place")
    return card


def _prompt_state() -> StateStore:
    state = StateStore()
    state.write_foundation(
        "module_config",
        {"name": "测试模组", "tone": "诡异", "era": "1920年代",
         "region": "美国东海岸", "world_setting": "表象下潜藏诡异。"},
        source="test", layer="module")
    state.write_foundation(
        "world_prefs", {"era": "1920年代", "tone": "常规"},
        source="test", layer="global")
    return state


class _FakeLLM:
    """按序返回预设背景卡的 LLM 假体（记录 stream_chat 收到的 messages）。"""

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = [json.dumps(p, ensure_ascii=False) for p in payloads]
        self.assistant_text = ""
        self.calls: list[dict] = []

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": messages, "tools": tools,
                           "temperature": kwargs.get("temperature")})
        self.assistant_text = (self._payloads.pop(0)
                               if self._payloads else "")
        yield {"type": "delta", "text": ""}


def _run_background(payloads: list[dict], state=None):
    """非 mock 路径跑 produce_background；返回 (结果或异常, llm)。"""
    old_mock = sw.mock_enabled
    sw.mock_enabled = lambda: False
    llm = _FakeLLM(payloads)
    try:
        try:
            out = asyncio.run(
                sw.Screenwriter(llm).produce_background(
                    state if state is not None else _prompt_state()))
            return out, llm
        except Exception as e:      # noqa: BLE001 - 测试要把异常类型带回断言
            return e, llm
    finally:
        sw.mock_enabled = old_mock


def case_schema() -> None:
    schema = sw.BACKGROUND_SCHEMA
    required = schema.get("required") or []
    prop = (schema.get("properties") or {}).get("initial_place") or {}
    check("schema.required 含 initial_place",
          "initial_place" in required, str(required))
    check("schema.required 保留原四字段",
          all(k in required for k in ("era", "region", "tone", "world_setting")),
          str(required))
    check("initial_place 为 string / minLength=1 / maxLength=60",
          prop.get("type") == "string" and prop.get("minLength") == 1
          and prop.get("maxLength") == 60, str(prop))

    valid = _valid_card()
    check("含 initial_place 的合法卡过机校",
          sw._validate_schema(valid, schema) is None,
          str(sw._validate_schema(valid, schema)))
    err_missing = sw._validate_schema(_missing_initial_place(), schema)
    check("缺 initial_place 机校失败且指名字段",
          bool(err_missing) and "initial_place" in err_missing,
          str(err_missing))
    err_empty = sw._validate_schema(_valid_card(initial_place=""), schema)
    check("空字符串 initial_place 机校失败（minLength=1）",
          bool(err_empty), str(err_empty))
    err_long = sw._validate_schema(
        _valid_card(initial_place="地" * 61), schema)
    check("initial_place 超 60 字机校失败（maxLength=60）",
          bool(err_long), str(err_long))
    check("initial_place 恰 60 字通过",
          sw._validate_schema(_valid_card(initial_place="地" * 60), schema)
          is None, "")


def case_prompt() -> None:
    state = _prompt_state()
    system_text = sw._BACKGROUND_SYSTEM
    user_text = sw.render_background_prompt(state)

    check("_BACKGROUND_SYSTEM 要求 initial_place",
          "initial_place" in system_text, system_text[-160:])
    check("_BACKGROUND_SYSTEM 说明 initial_place 与 region 区分",
          "具体地点" in system_text and "region" in system_text
          and "地理区域" in system_text, system_text[-200:])
    check("render_background_prompt 要求 initial_place",
          "initial_place" in user_text, user_text[-220:])
    check("render_background_prompt 输出格式含 initial_place 键",
          '"initial_place"' in user_text, user_text[-220:])
    check("render_background_prompt 说明 initial_place 与 region 区分",
          "具体地点" in user_text and "region" in user_text
          and "地理区域" in user_text, user_text[-260:])


def case_mock() -> None:
    old_mock = sw.mock_enabled
    sw.mock_enabled = lambda: True
    try:
        card = sw.Screenwriter(None).produce_background_sync(StateStore())
    finally:
        sw.mock_enabled = old_mock
    check("mock 背景卡含 initial_place",
          bool(str(card.get("initial_place") or "").strip()), str(card))
    check("mock initial_place 值等于 mock region",
          card.get("initial_place") == card.get("region")
          and card.get("initial_place") == "（mock）美国东海岸小镇", str(card))
    check("mock 背景卡过 BACKGROUND_SCHEMA 机校",
          sw._validate_schema(card, sw.BACKGROUND_SCHEMA) is None, str(card))
    direct = sw.Screenwriter(None)._mock_background()
    check("_mock_background 自身含 initial_place",
          direct.get("initial_place") == direct.get("region"), str(direct))


def case_retry_success() -> None:
    missing = _missing_initial_place()
    good = _valid_card(initial_place="（test）图书馆二楼")
    out, llm = _run_background([missing, good])

    check("缺 initial_place → 第一次失败后重试一次成功",
          isinstance(out, dict)
          and sw._validate_schema(out, sw.BACKGROUND_SCHEMA) is None,
          str(out))
    check("重试次数不变：恰好 2 次 LLM 调用",
          len(llm.calls) == 2, f"calls={len(llm.calls)}")
    check("成功结果采用第二次的合法 initial_place",
          isinstance(out, dict) and out.get("initial_place") == "（test）图书馆二楼",
          str(out))
    retry_msgs = llm.calls[1]["messages"] if len(llm.calls) > 1 else []
    retry_text = str((retry_msgs[-1] or {}).get("content") or "") if retry_msgs else ""
    check("重试消息附 initial_place 违反说明",
          "initial_place" in retry_text, retry_text[:200])
    check("重试仍携带原 system+user 上下文（末尾追加一条）",
          len(retry_msgs) == 3
          and retry_msgs[0].get("role") == "system"
          and retry_msgs[1].get("role") == "user"
          and retry_msgs[2].get("role") == "user",
          f"roles={[m.get('role') for m in retry_msgs]}")
    check("背景线温度不变（两次均传 0.2）",
          all(c.get("temperature") == sw.BACKGROUND_TEMPERATURE
              for c in llm.calls), str([c.get("temperature") for c in llm.calls]))


def case_retry_empty_then_ok() -> None:
    out, llm = _run_background(
        [_valid_card(initial_place=""), _valid_card(initial_place="（test）地下室")])
    check("空 initial_place 同样触发重试并成功",
          len(llm.calls) == 2 and isinstance(out, dict)
          and out.get("initial_place") == "（test）地下室",
          f"calls={len(llm.calls)} out={out}")


def case_two_missing_fail() -> None:
    out, llm = _run_background(
        [_missing_initial_place(), _missing_initial_place()])
    check("两次缺 initial_place → 抛 BackgroundIntegrationError",
          isinstance(out, BackgroundIntegrationError),
          f"{type(out).__name__}: {out}")
    check("重试次数不变：两次失败共 2 次调用",
          len(llm.calls) == 2, f"calls={len(llm.calls)}")
    check("失败信息为背景整合失败口径",
          "背景整合失败" in str(out), str(out)[:200])


def _seed_state(module_region: str | None = None) -> StateStore:
    state = StateStore()
    if module_region is not None:
        state.write_foundation("module_config", {"region": module_region},
                               source="test", layer="module")
    return state


def _place_names(state: StateStore) -> list[str]:
    return [str(((e.get("data") or {}).get("core") or {}).get("name") or "")
            for e in state.list_entities(only_world=False)
            if e.get("type") == "place"]


def case_seed_uses_initial_place() -> None:
    state = _seed_state(module_region="（test）模组地域")
    setup = CharacterSetup()
    place_id = setup.seed_initial_scene(
        state, {"region": "（test）大区地域",
                "initial_place": "（test）开场具体地点"})
    now = state.get_data("clock", "now", {}) or {}
    active = entity_scan.get_active_scene(state)
    check("seed 优先 card.initial_place 建 place（不是 region）",
          bool(place_id) and _place_names(state) == ["（test）开场具体地点"],
          f"place_id={place_id!r} places={_place_names(state)!r}")
    check("seed clock.now.place = initial_place",
          now.get("place") == "（test）开场具体地点", str(now))
    check("seed scene.active 指向 initial_place place",
          active.get("entity_id") == place_id
          and active.get("name") == "（test）开场具体地点", str(active))


def case_seed_fallbacks() -> None:
    setup = CharacterSetup()

    # 旧夹具形态：只有 region，无 initial_place → 回退 card.region
    state = _seed_state(module_region="（test）模组地域")
    place_id = setup.seed_initial_scene(state, {"region": "（test）旧夹具地域"})
    check("旧夹具只有 region：seed 仍回退 card.region",
          bool(place_id) and _place_names(state) == ["（test）旧夹具地域"],
          f"places={_place_names(state)!r}")
    check("旧夹具只有 region：clock.now.place = card.region",
          (state.get_data("clock", "now", {}) or {}).get("place")
          == "（test）旧夹具地域", str(state.get_data("clock", "now", {})))

    # initial_place 空/空白 → 回退 card.region
    for idx, empty in enumerate(("", "   ")):
        state = _seed_state(module_region="（test）模组地域")
        setup.seed_initial_scene(
            state, {"initial_place": empty, "region": "（test）回退地域"})
        check(f"initial_place 空值[{idx}]：回退 card.region",
              _place_names(state) == ["（test）回退地域"],
              f"places={_place_names(state)!r}")

    # card 两级都空 → 回退 module_config.region
    state = _seed_state(module_region="（test）模组地域")
    setup.seed_initial_scene(
        state, {"initial_place": "", "region": ""})
    check("card initial_place/region 都空：回退 module_config.region",
          _place_names(state) == ["（test）模组地域"],
          f"places={_place_names(state)!r}")

    # 三级都空 → 零行为
    state = _seed_state()
    res = setup.seed_initial_scene(state, {"initial_place": "", "region": ""})
    now = state.get_data("clock", "now", {}) or {}
    check("三级都空：零 place / clock.place 空 / scene.active 空 / 返回空串",
          res == "" and _place_names(state) == []
          and not str(now.get("place") or "").strip()
          and entity_scan.get_active_scene(state).get("entity_id") == "",
          f"res={res!r} places={_place_names(state)!r} active="
          f"{entity_scan.get_active_scene(state)!r}")


def main() -> int:
    print("编剧 initial_place 契约测试：")
    case_schema()
    case_prompt()
    case_mock()
    case_retry_success()
    case_retry_empty_then_ok()
    case_two_missing_fail()
    case_seed_uses_initial_place()
    case_seed_fallbacks()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
