# -*- coding: utf-8 -*-
"""C1 地点子串误配回归。

验证 ``scene_graph._kp_location_mentions`` 的前边界判定：
  - 黑缝里 / 门缝里 中的「缝里」不提取；
  - 在缝里 / 走到缝里 / 句首「缝里」仍提取；
  - 走进石阶 / 在石阶 等真实地名不误伤；
  - R100 原句不再产生 kp_place=缝里，也不触发地点待确认；
  - placement.importance=="ambient" 的 place（壁根）不进入地点候选；
  - resident（石阶/缝里）仍进入候选；
  - R26 原句「贴着壁根拐过去」不再产生 kp_place=壁根。

运行：``python -X utf8 -B tests/test_scene_graph_location_mentions.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

config.TUNABLE.setdefault("observability", {})["enabled"] = False

from coc import scene_graph as sg  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
R100_TEXT = "你撬开的这一线黑缝里没有声音，只有潮湿的空气涌出来。"
R26_TEXT = "你贴着壁根拐过去。"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


class FakeState:
    """只提供这两个函数所需的只读/写入面（不依赖完整引擎）。"""

    def __init__(self, places, clock_place: str = ""):
        self._places = []
        for item in places:
            pid, name = item[0], item[1]
            data = {"core": {"name": name}}
            if len(item) >= 3 and isinstance(item[2], dict):
                data["placement"] = item[2]
            self._places.append({"id": pid, "type": "place", "data": data})
        self._data = {}
        if clock_place:
            self._data[("clock", "now")] = {"place": clock_place}
        self._data[(sg.STATE_TYPE, sg.LOC_KEY)] = {}

    def list_entities(self, only_world: bool = False):
        return list(self._places)

    def get_entity(self, entity_id):
        for ent in self._places:
            if ent.get("id") == entity_id:
                return ent
        return None

    def get_data(self, type_name, key, default=None):
        return self._data.get((type_name, key), default)

    def set_data(self, type_name, key, value, source=""):
        self._data[(type_name, key)] = value


def _mentions(places, text: str, pc_name: str = "") -> list[dict]:
    return sg._kp_location_mentions(FakeState(places), text, pc_name)


def _names(mentions: list[dict]) -> list[str]:
    return [str(m.get("name") or "") for m in mentions]


def test_black_crack_rejected() -> None:
    print("-- 更长词内部子串不提取 --")
    names = _names(_mentions([("p_feng", "缝里")], "你撬开的这一线黑缝里没有声音。"))
    check("黑缝里 不提取「缝里」", "缝里" not in names, f"names={names}")

    names = _names(_mentions([("p_feng", "缝里")], "你把耳朵贴在门缝里听。"))
    check("门缝里 不提取「缝里」", "缝里" not in names, f"names={names}")


def test_valid_occurrences_kept() -> None:
    print("-- 真实地点提及仍提取 --")
    mentions = _mentions([("p_feng", "缝里")], "你在缝里看见一道光。")
    check("在缝里 仍提取", _names(mentions) == ["缝里"],
          f"mentions={mentions}")
    check("在缝里 surface=缝里",
          bool(mentions) and mentions[0].get("surface") == "缝里",
          f"mentions={mentions}")

    names = _names(_mentions([("p_feng", "缝里")], "缝里没有声音，你听见自己的呼吸。"))
    check("句首「缝里」仍提取", "缝里" in names, f"names={names}")

    names = _names(_mentions([("p_feng", "缝里")], "你走到缝里停下。"))
    check("走到缝里 仍提取", "缝里" in names, f"names={names}")

    names = _names(_mentions([("p_hall", "大厅"), ("p_feng", "缝里")],
                             "你看着黑缝里，然后把灯探进缝里。"))
    check("同句多处 occurrence：有一处合法即提取",
          "缝里" in names, f"names={names}")


def test_real_places_not_hurt() -> None:
    print("-- 真实地名不误伤 --")
    names = _names(_mentions([("p_stairs", "石阶")], "你走进石阶。"))
    check("走进石阶 仍提取", "石阶" in names, f"names={names}")

    names = _names(_mentions([("p_stairs", "石阶")], "你在石阶上坐下。"))
    check("在石阶 仍提取", "石阶" in names, f"names={names}")

    names = _names(_mentions([("p_stairs", "石阶")], "你推开木门，石阶就在眼前。"))
    check("标点后的石阶 仍提取", "石阶" in names, f"names={names}")


def test_r100_original_sentence() -> None:
    print("-- R100 原句 --")
    places = [("p_feng", "缝里"), ("p_dock", "码头")]
    mentions = _mentions(places, R100_TEXT)
    check("R100 原句不提取「缝里」", mentions == [],
          f"mentions={mentions}")

    state = FakeState(places, clock_place="码头")
    trace = lambda *_a, **_k: None  # noqa: E731
    reps = [sg._check_location_consistency(state, {}, r, R100_TEXT, "", trace)
            for r in (1, 2, 3)]
    check("R100 不产生 kp_place=缝里",
          all(not r.get("kp_place") for r in reps),
          f"kp_place={[r.get('kp_place') for r in reps]}")
    check("R100 不触发 location_suspect",
          all(r.get("conflict") is False and r.get("suspect") is False
              for r in reps),
          f"reports={reps}")


def test_ambient_not_candidate() -> None:
    print("-- ambient 细节不进入地点候选 --")
    places = [
        ("p_wall", "土壁", {"importance": "major"}),
        ("p_wallbase", "壁根", {"importance": "ambient",
                                "parent_id": "p_wall"}),
        ("p_corner", "转角那头", {"importance": "minor"}),
    ]
    state = FakeState(places, clock_place="转角那头")
    forms = sg._loc_place_forms(state)
    ids = {pid for _s, pid, _n in forms}
    check("ambient 壁根 不在 _loc_place_forms",
          "p_wallbase" not in ids, f"forms={forms}")
    check("resident 土壁/转角那头 仍在候选",
          {"p_wall", "p_corner"} <= ids, f"forms={forms}")

    mentions = sg._kp_location_mentions(state, R26_TEXT, "")
    check("R26 原句不提取 ambient 壁根",
          all(m.get("name") != "壁根" for m in mentions),
          f"mentions={mentions}")

    trace = lambda *_a, **_k: None  # noqa: E731
    rep = sg._check_location_consistency(state, {}, 26, R26_TEXT, "", trace)
    check("R26 原句不产生 kp_place=壁根",
          not rep.get("kp_place") and rep.get("conflict") is False,
          f"rep={rep}")
    check("R26 原句不触发 location_suspect",
          rep.get("suspect") is False, f"rep={rep}")


def test_resident_still_candidate() -> None:
    print("-- resident 地点仍进入候选 --")
    places = [
        ("p_stairs", "石阶", {"importance": "minor"}),
        ("p_feng", "缝里", {"importance": "major"}),
    ]
    state = FakeState(places)
    forms = sg._loc_place_forms(state)
    ids = {pid for _s, pid, _n in forms}
    check("resident 石阶/缝里 仍是 location 候选",
          {"p_stairs", "p_feng"} <= ids, f"forms={forms}")

    stairs = _names(sg._kp_location_mentions(state, "你走进石阶。", ""))
    check("resident 石阶 仍可提取", "石阶" in stairs, f"names={stairs}")
    feng = _names(sg._kp_location_mentions(state, "你在缝里看见一道光。", ""))
    check("resident 缝里 仍可提取", "缝里" in feng, f"names={feng}")


def main() -> int:
    print("C1 地点子串误配 · scene_graph 地点提及前边界：")
    test_black_crack_rejected()
    test_valid_occurrences_kept()
    test_real_places_not_hurt()
    test_r100_original_sentence()
    test_ambient_not_candidate()
    test_resident_still_candidate()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
