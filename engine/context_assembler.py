"""
主干模块④：上下文组装器（不可拆卸、不可禁用）
==============================================
职责：
  - 组装给 AI 的全部信息（六层结构：静态层 / 状态层 / 场景层 /
    工具结果层 / 蓝图层 / 控制层）
  - 每层上下文必须有硬性上限 + 优先级裁剪策略
  - 提示词分层预留：通用 KP 规则与规则专属规则分离注入
  - 提示词只是控制层最终输出，功能不靠堆提示词实现
"""
from __future__ import annotations

import sys, os
import config  # noqa: E402  运行时读 OOC_WINDOW_ENABLED / OOC_KEEP_ROUNDS（开关法）
from config import CONTEXT_BUDGET, HISTORY_MAX_MESSAGES, PROMPTS_DIR  # noqa: E402
from .errors import ContextError  # noqa: E402

# 蓝图叠加不替换（M2 第七节）：第 6 层 blueprint 位于 tool_result 与 control 之间；
# 既有五层语义与来源不变，禁止平级第二装配路径。
LAYER_ORDER = ["static", "state", "scene", "tool_result", "blueprint", "control"]
LAYER_COUNT = len(LAYER_ORDER)   # 显式层数（=6），装配器层清单的唯一计数点

# KP 上下文里最多保留最近 N 条 type=ooc 场外发言（更早的 OOC 裁掉；
# 普通 user/assistant 消息不动）。后台 AI 不读 OOC；当前轮 OOC 输入另走
# assemble 的 player_input 追加，不受此裁剪影响。
OOC_KEEP_COUNT = 3


def _strip_ooc_lines(text: str) -> str:
    """删行首（可含空白）`//` 行 + 含 `//骰子给你` 的旧标记行，其余逐字保留。"""
    kept = []
    for line in str(text or "").split("\n"):
        if line.lstrip().startswith("//") or "//骰子给你" in line:
            continue
        kept.append(line)
    return "\n".join(kept)


def _filter_ooc_window(history: list[dict], keep_rounds: int) -> list[dict]:
    """OOC 最近 N 个 assistant 回合窗口。

    · 窗口 = 从末尾数第 N 个 assistant 消息起（不足 N 个 = 全部在窗口内）；
    · 窗口内消息原样；窗口外的 **assistant** 消息删 OOC 行，删后为空则丢弃；
    · user 消息、当前玩家输入（assemble 实参）不动；不修改入参 history。
    """
    keep = max(0, int(keep_rounds))
    asst_pos = [i for i, m in enumerate(history)
                if m.get("role") == "assistant"]
    if keep >= len(asst_pos):
        return history
    start = asst_pos[-keep] if keep else len(history)
    out: list[dict] = []
    for i, m in enumerate(history):
        if i < start and m.get("role") == "assistant":
            content = _strip_ooc_lines(m.get("content", ""))
            if not content.strip():
                continue
            m = {**m, "content": content}   # 复制，不修改存档/回放层原条目
        out.append(m)
    return out


def _keep_recent_ooc(history: list[dict], keep: int) -> list[dict]:
    """只保留最近 keep 条 type=ooc 条目，其余条目原样、顺序不变。

    · OOC 条数 ≤ keep → 原样返回（不复制）；
    · 超出时只裁最旧的 OOC，普通 user/assistant 消息一条不动；
    · 不修改入参 history（返回新列表，条目对象不原地改写）；
    · 当前轮 OOC 输入不在 history 里（由 assemble 的 player_input 追加）。
    """
    keep = max(0, int(keep))
    ooc_pos = [i for i, m in enumerate(history) if m.get("type") == "ooc"]
    if len(ooc_pos) <= keep:
        return history
    drop = set(ooc_pos[: len(ooc_pos) - keep])
    return [m for i, m in enumerate(history) if i not in drop]


class ContextAssembler:
    """六层上下文容器与组装器。模块通过通信原语注入内容，本类负责裁剪与组装。"""

    def __init__(self) -> None:
        # layer -> list[{content, priority, source, round}]
        self._layers: dict[str, list[dict]] = {k: [] for k in LAYER_ORDER}
        self._prompts_cache: dict[str, str] = {}
        # 裁断事件的**观测点**。
        # assemble() 里真裁了最旧消息（len(h) > HISTORY_MAX_MESSAGES）才置 True；
        # 零新读取、零新注入——只给 game_loop 在开关下读一次。
        # ``pending_round`` 由 game_loop 在开关下轮初写入（不改 assemble 签名，
        # 避免实例侧包装的实参契约变化）。
        self.last_context_cut: bool = False
        self.last_cut_round: int | None = None
        self.pending_round: int | None = None

    def reset_round(self) -> None:
        """每轮开始清空动态层；静态层内容每轮由会话重新注入（保证存档恢复后一致）。"""
        for k in LAYER_ORDER:
            self._layers[k] = []

    # ------------------------------------------------------
    # 注入入口（供通信原语调用）
    # ------------------------------------------------------
    def inject(self, layer: str, content: str, priority: int = 5, source: str = "program",
               round_no: int = 0) -> None:
        if layer not in LAYER_ORDER:
            raise ContextError(f"未知上下文层 '{layer}'（合法：{LAYER_ORDER}）")
        if not content or not content.strip():
            return
        self._layers[layer].append({
            "content": content.strip(), "priority": priority,
            "source": source, "round": round_no,
        })

    # ------------------------------------------------------
    # 优先级裁剪（priority 数值小 = 更重要；控制层最后裁）
    # ------------------------------------------------------
    def _trim_layer(self, layer: str, entries: list[dict]) -> str:
        budget = CONTEXT_BUDGET[layer]
        entries = sorted(entries, key=lambda e: e["priority"])
        parts, used = [], 0
        for e in entries:
            c = e["content"]
            if used + len(c) <= budget:
                parts.append(c)
                used += len(c)
            else:
                remain = budget - used
                if remain > 120:  # 还能放下截断版
                    parts.append(c[: remain - 3] + "…")
                    used = budget
                break
        text = "\n".join(parts)
        # 极端超限（静态层预算被超长角色卡撑爆时）：头尾保留
        if len(text) > budget:
            half = budget // 2
            text = text[:half] + "\n…[中部裁剪]…\n" + text[-half:]
        return text

    # ------------------------------------------------------
    # 提示词分层
    # ------------------------------------------------------
    def load_prompt(self, name: str) -> str:
        if name not in self._prompts_cache:
            with open(os.path.join(PROMPTS_DIR, name), "r", encoding="utf-8") as f:
                self._prompts_cache[name] = f.read()
        return self._prompts_cache[name]

    def set_prompt(self, name: str, text: str | None = None) -> None:
        """运行时替换提示词文本：预置 _prompts_cache，
        下一轮 load_prompt(name) 即返回新文本。
        text=None 清缓存恢复读文件（恢复默认通道）。
        实例级全局生效（单 assembler；会话级隔离待实现）；替换态不持久化，重启回落文件。
        替换文本仍走 static 层裁剪管道（_trim_layer + CONTEXT_BUDGET），不绕硬上限。"""
        if text is None:
            self._prompts_cache.pop(name, None)
        else:
            self._prompts_cache[name] = text

    # ------------------------------------------------------
    # 组装为 DeepSeek（OpenAI 兼容）消息序列
    # ------------------------------------------------------
    def assemble(self, history: list[dict], player_input: str,
                 perspective: str | None = None) -> list[dict]:
        """
        返回 messages：
          [0] system = 通用KP规则 + 规则专属规则（静态层：规则摘要）
          [1] system = 状态层+场景层+工具结果层+蓝图层+控制层 快照（每轮重建）
          [...]      = 对话历史（超出上限裁掉最旧）
          [-1] user  = 本轮玩家输入

        多视角预留：perspective 缺省 None 与历史行为一致。
        当前单玩家引擎不改变组装结果；启用多视角时仅内部
        按视角过滤/改写各层内容（本签名与消息结构不变）。

        把「本轮是否裁断」记录到
        ``last_context_cut/last_cut_round``；轮号经 ``pending_round`` 由
        game_loop 在开关下轮初写入（**签名不变**——实例侧包装的实参契约
        不受影响）。缺省全 None 时与历史行为逐项一致（零行为）。
        """
        static_text = self._trim_layer("static", self._layers["static"])
        state_text = self._trim_layer("state", self._layers["state"])
        scene_text = self._trim_layer("scene", self._layers["scene"])
        tool_text = self._trim_layer("tool_result", self._layers["tool_result"])
        # 蓝图层（第 6 层）：程序生成的 RoundBlueprint（只读事实/目标/查询句柄）
        blue_text = self._trim_layer("blueprint", self._layers["blueprint"])
        # 控制层：约束仲裁后的隐藏指令（优先级排序，不合并语义）
        control_text = self._trim_layer("control", self._layers["control"])

        snapshot = "\n\n".join(x for x in [
            f"【状态层（当前事实，叙事必须与之一致）】\n{state_text}" if state_text else "",
            f"【场景层】\n{scene_text}" if scene_text else "",
            f"【工具结果层（最近检定/结算结果，必须依据）】\n{tool_text}" if tool_text else "",
            f"【蓝图层】\n{blue_text}" if blue_text else "",
            f"【控制层（隐藏指令，玩家不可见，必须遵守）】\n{control_text}" if control_text else "",
        ] if x)

        messages: list[dict] = [
            {"role": "system", "content": static_text},
        ]
        if snapshot:
            messages.append({"role": "system", "content": snapshot})

        # 历史窗口（白名单构造：仅 role/content 进 LLM messages——history 的 type 等存储层
        # 字段不外流。// 场外标记只存档/回放，DeepSeek 对未知字段行为未定义防 400）
        # OOC 最近 N 轮窗口：只裁发给模型的 history；不改 history
        # 存储 / display / 存档 / 提示词。开关=0 回旧行为（原样进 messages）。
        # OOC 条目（type=ooc 的玩家场外发言）：KP 只回看最近 OOC_KEEP_COUNT 条，
        # 更早的 OOC 裁掉、普通 user/assistant 不动（与【OOC 通道】“后台 AI
        # 不读 OOC、KP 可有限回看”一致）。**当前 OOC 输入不受影响**——它由下方
        # player_input 追加为最后一条 user。依据：分工原则（程序只做机械裁剪，
        # 不判断语义）；开关法（复用 OOC_WINDOW_ENABLED，=0 回旧行为）；剃刀
        # （不新增开关/状态/缓存，单点裁剪）。不改存储/display/存档/提示词。
        if config.OOC_WINDOW_ENABLED:
            history = _filter_ooc_window(history, config.OOC_KEEP_ROUNDS)
            history = _keep_recent_ooc(history, OOC_KEEP_COUNT)
        h = [{"role": m["role"], "content": m["content"]}
             for m in history if m.get("role") in ("user", "assistant") and m.get("content")]
        # 裁断观测：真裁了才置 True（口径 = 白名单后条数超上限）。
        self.last_context_cut = len(h) > HISTORY_MAX_MESSAGES
        self.last_cut_round = self.pending_round
        messages.extend(h[-HISTORY_MAX_MESSAGES:])

        if player_input and player_input != "__START__":
            messages.append({"role": "user", "content": player_input})
        return messages

    # ---- 调试视图：完整六层快照（供轨迹面板/测试断言）----
    def debug_snapshot(self) -> dict:
        return {
            layer: [e["content"][:120] for e in sorted(self._layers[layer], key=lambda e: e["priority"])]
            for layer in LAYER_ORDER
        }
