"""
AI 跑团引擎 - 中性设置层（引擎机制常量 + override 机制）
=========================================================
本文件 = 中性常量（引擎机制：LLM 适配、上下文预算、状态类型、路径机制、
守卫开关/词表、授权、分段缓冲、认知契约、调试探针）+ get/override 机制。
config.py = 实例常量（COC 内容与词表），经 `from engine.settings import *`
转发本文件全部公开名。

分层口径：
  - env-flag 机制开关 → 留核心（本文件）——机制开关不是词表内容
  - TUNABLE 按键劈：中性键（format_discipline / observability）在本文件；
    实例键在 config.py，合并后由 config.TUNABLE 对外
  - 词表分层：五层注入标记 / 协议内部术语 / W 级 → 核心；
    26 蛇形模块名 → 实例（config.py）

注意：模块级属性 = 缺省值，override 只影响 get() 读取。
"""
import os

# 尝试加载 .env（若安装了 python-dotenv）——env 读取集中在位，须先于一切解析
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# 引擎根目录（本文件位于 engine/ 下，向上一级）；路径常量经此拼接
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env_flag(name: str, default: str) -> bool:
    """布尔开关统一解析出口（三开关极性统一 + 非法值留痕）。
    显式 0/false/no → False；1/true/yes → True；未设 → default；
    非法值 → print 警告 + True（安全极性：过滤/纪律/扫描类开关非法值宁可多开不静默关）。"""
    raw = os.getenv(name)
    if raw is None:
        raw = default
    v = raw.strip().lower()
    if v in ("0", "false", "no"):
        return False
    if v in ("1", "true", "yes"):
        return True
    print(f"[config] 留痕：环境变量 {name}={raw!r} 非法，按安全极性（开启）处理")
    return True


# ============================================================
# 中性常量缺省表（_DEFAULTS）
# ============================================================
_DEFAULTS = {
    # ------------------------------------------------------
    # 一、LLM 适配层配置（附录A：LLM 适配层强制约束）——核心：llm_client
    # ------------------------------------------------------
    # DeepSeek API Key：从 .env 读取（DEEPSEEK_API_KEY=sk-xxxx）
    "DEEPSEEK_API_KEY": os.getenv("DEEPSEEK_API_KEY", ""),

    # OpenAI 兼容 base_url：DeepSeek 官方地址；换其他兼容服务时改这里
    "LLM_BASE_URL": os.getenv("LLM_BASE_URL", "https://api.deepseek.com"),

    # 模型名：deepseek-chat（V3 系列）/ deepseek-reasoner（R1 系列）
    "LLM_MODEL": os.getenv("LLM_MODEL", "deepseek-chat"),

    # 叙事生成参数（待调优）
    "LLM_TEMPERATURE": float(os.getenv("LLM_TEMPERATURE", "1.1")),   # 创意叙事建议 1.0~1.3
    "LLM_MAX_TOKENS": int(os.getenv("LLM_MAX_TOKENS", "2048")),      # 单次叙事上限

    # Mock 模式开关：
    #   "auto"  = 有 API Key 用真实 API，无 Key 自动降级 Mock（推荐）
    #   "1"/"true" = 强制 Mock（离线测试全流程）
    #   "0"/"false" = 强制真实 API
    "ENGINE_MOCK": os.getenv("ENGINE_MOCK", "auto"),

    # LLM 请求失败重试次数与超时（秒）
    "LLM_MAX_RETRIES": 1,
    "LLM_TIMEOUT": 120,

    # 单回合内 AI 工具调用循环上限（防止无限循环）
    "MAX_TOOL_LOOP": 4,

    # ------------------------------------------------------
    # 二、上下文五层硬上限
    # 单位：字符。超限时按优先级裁剪，控制层永远最后被裁。
    # ------------------------------------------------------
    "CONTEXT_BUDGET": {
        "static":      7000,   # 静态层：规则摘要、世界设定、角色卡
                               # 7000 覆盖最坏组合：kp_general 5880 + coc_rules 687
                               # + 背景卡 216 + 世界引力 40 + 玩家角色卡 41 = 6864，
                               # 另含段间换行（组装文本实长 6868，余量 132）。
                               # 不足时由 _trim_layer 依 priority 依次裁尾，低优段先牺牲；
                               # 再扩需按同一口径重新评估。
        "state":       2000,   # 状态层：HP、SAN、技能、物品、线索、白名单、提取档案（二期扩容）
        "scene":       1500,   # 场景层：当前场景、NPC、时间
        "tool_result": 1000,   # 工具结果层：最近规则引擎结果
        "control":     2200,   # 控制层：叙事约束、隐藏指令、权限提示（二期 25 模块扩容）
    },

    # 对话历史保留轮数（超出裁掉最旧的；待调优）
    "HISTORY_MAX_MESSAGES": 16,

    # ------------------------------------------------------
    # 三、核心状态类型冻结表（核心状态类型不超过 10 种）
    # 主干预注册，带版本号；新增类型必须由模块通过 register_type 动态注册。
    # ------------------------------------------------------
    "CORE_STATE_TYPES": {
        "entity":           {"version": 1, "desc": "实体：PC/NPC/物品/地点（type+id+data）"},
        "tag":              {"version": 1, "desc": "标签：entity_id+tag+source+weight，双向查询"},
        "event_log":        {"version": 1, "desc": "行为事件日志：追加式，只增不删"},
        "world_foundation": {"version": 1, "desc": "世界地基：跨模组持久世界状态"},
    },

    # 实体类型 → ID 前缀映射（全局唯一 ID 注册表）
    "ENTITY_ID_PREFIX": {
        "pc": "pc", "npc": "npc", "item": "item", "place": "place", "unknown": "unk",
    },

    # ------------------------------------------------------
    # 六、路径机制（中性部分）——PROMPTS_DIR 由 context_assembler（五部件）消费，
    # SAVES_DIR 由 session_manager（五部件）消费
    # ------------------------------------------------------
    "PROMPTS_DIR": os.path.join(_ROOT, "prompts"),
    "SAVES_DIR": os.path.join(_ROOT, "saves"),

    # ------------------------------------------------------
    # 七、（本节中性开关见下）——RESPONSE_FILTER_ENABLED 属 COC 入口实现面，留 config.py
    # ------------------------------------------------------

    # ------------------------------------------------------
    # 八、AI 输出敏感词检测——机制开关 + 核心词表（标记/术语/W 级=核心）
    # ------------------------------------------------------
    # 开启后轮末扫描 AI 叙事全文（单一入参；玩家输入与工具结构数据一律不扫——I 级规则）：
    #   H 级（hard，结构泄漏）→ trace 标记 blocked:true + 叙事重写（命中片段替换为 [已屏蔽] 后入档）；
    #   W 级（warn，语义/状态词）→ 仅 trace 标记，不阻断不重写。
    # 无命中时 trace 与现状完全一致（无新增条目/字段），前端轨迹面板默认无变化（命中时可选显示）。
    # 环境变量 SENSITIVE_WORD_SCAN_ENABLED=1 开启；默认关闭＝现状零行为。
    # 极性统一安全默认：非法值=警告+开启（检测类开关多扫不漏）；未设仍为关。
    "SENSITIVE_WORD_SCAN_ENABLED": _env_flag("SENSITIVE_WORD_SCAN_ENABLED", "0"),

    # H 级-结构标记：五层注入标记的实际全角前缀（与 context_assembler L106-109 注入格式一致；
    # 用户口径"纯字符串包含"。注意实际系统是【】全角而非 [] 半角，按实况收口）。
    "SENSITIVE_HARD_MARKERS": ("【控制层", "【静态层", "【状态层", "【场景层", "【工具结果层"),
    # H 级-协议级内部术语（结构标记 + 内部术语（module_/tool_calls/entity_id 等））：
    # module_/gen__/trunk__ 为前缀形态（重写时连带后续标识符整体替换，避免留尾巴）；
    # gen__/trunk__ 为前缀形态（与六.1 白名单工具名前缀同源语义：叙事中出现工具名=原始调用泄漏）。
    # "隐藏指令""系统提示词"按 H 级（结构泄漏）处理——
    # 两词在 AI 叙事中出现 = AI 自述收到隐藏指令/系统提示词，属元叙事泄漏本体而非自然短语；
    # H 级语义=轮末 mask 重写入档（开关开时）+ 段级续写，不再只是 trace。
    # 只扫 AI 输出不扫玩家输入（I 级规则不变），避免误伤玩家原文。
    "SENSITIVE_HARD_TERMS": ("module_", "tool_calls", "entity_id", "control_layer", "gen__", "trunk__",
                             "隐藏指令", "系统提示词"),
    # W 级：语义短语 + 状态词 pending（词边界匹配）。
    # "隐藏指令""系统提示词"已归 H 级（见 SENSITIVE_HARD_TERMS 注释），
    # 其余 W 级不动——本表现仅存 pending。
    "SENSITIVE_WARN_WORDS": ("pending",),

    # ------------------------------------------------------
    # 九、检定纪律开关（输出校验 + 重写上限）——机制开关
    # ------------------------------------------------------
    # 默认开（CHECK_DISCIPLINE_ENABLED=1 默认开，可设 0）。
    # 急停（设 0）时：第 3 层不拦、第 4 层不重写；
    # 第 1 层（提示词【检定纪律】）与第 2 层（检定候选，走模块开关 check_trigger）不受此开关控制。
    # 开关在 game_loop 轮末守卫处运行时读取（测试可 patch，同 SENSITIVE_WORD_SCAN_ENABLED 先例）。
    # 本开关同时门禁步 5.6 输出格式白名单守卫（设 0 = 格式拦截同步急停）。
    "CHECK_DISCIPLINE_ENABLED": _env_flag("CHECK_DISCIPLINE_ENABLED", "1"),

    # ------------------------------------------------------
    # 十、输出格式守卫符号表（过渡期程序兜底——盲AI已在 prompt 层落地，
    #     AI 仍污染时由程序拦截；定位：认知改造生效后可放宽/拆除）——通用 markdown 符号集
    # ------------------------------------------------------
    # 扫描对象：仅 AI 叙事 round_text（game_loop 步 5.6 轮末逐行扫描，detect_format_violation）。
    # 命中 → 沿用重写机制（上限 TUNABLE format_discipline.rewrite_limit=2，
    # 警示语 game_loop._FORMAT_REWRITE_WARN）→ 仍违规放行 + trace 留痕。
    # 开关沿用节九 CHECK_DISCIPLINE_ENABLED（默认开；.env 设 0 急停=不拦截）。
    # 规则口径：
    #   - 禁则符号出现即违规；全角变体同拦（半/全角是同类符号，字面口径≠意图），
    #     字符集成对登记：* ＊ / _ ＿ / # ＃ / > ＞ / 【】与[]（方括号全半角）/ ~~（删除线无全角变体）；
    #   - 括号类单只不配对亦拦；单 ~ 与全角 ～ 放行（中文语气符常见，防误伤），
    #     仅 ~~ 拦（～～ 按字面不拦）；
    #   - 圆括号只拦"独立成行"（整行剥首尾空白后完整被一对圆括号包住，全/半角同口径）；
    #     行内/行尾圆括号、带尾注（（观察）。）、不配对独立行（（判定）均放行；
    #   - OOC 行内符号不豁免（// 开头=OOC，但内容仍须纯文本，// 非逃逸口）；
    #     "//" 单独成行=违规（分隔符，不是 OOC）；
    #   - 不拦：—— 破折号、引号、「」、…… 省略号、空行、正常标点。
    "FORMAT_GUARD_SYMBOLS": (
        "*", "＊",              # 星号（半/全角）
        "_", "＿",              # 下划线（半/全角）
        "#", "＃",              # 井号（半/全角）
        ">", "＞",              # 尖括号（半/全角）
        "【", "】",              # 方头括号（单只即拦）
        "[", "]", "［", "］",    # 方括号（半/全角，单只即拦）
        "~~",                   # 删除线（仅双波浪线；单 ~ 与全角 ～ 放行）
    ),

    # ------------------------------------------------------
    # 十三、测试协议与数据授权——consent_store（observability 家族，核心）
    # ------------------------------------------------------
    # 授权状态存储（engine/consent_store.py 单点读写）：sha256(access_key)[:16] 哈希桶，
    # 不存明文 key、不引入 user 表；无 key 落 default 桶。
    "USER_CONSENTS_PATH": os.path.join(_ROOT, "config", "user_consents.json"),
    # 受控目录：content_review=true 时存档旁路单写 saves/review/{key_hash}/{session哈希}.json，
    # 只含 history/display 两键；撤回（true→false 转变）即 rmtree 桶目录。saves/ 整目录已 gitignore。
    "REVIEW_COPY_DIR": os.path.join(_ROOT, "saves", "review"),
    "CONSENT_KEY_HASH_LEN": 16,

    # ------------------------------------------------------
    # 十五、分段缓冲前置守卫
    # ------------------------------------------------------
    # 把轮末守卫的既有检测能力（格式违规 + 敏感词）从"档案面"前移到"段级守卫（屏面）"：
    # AI delta 不直通 yield，先入缓冲，累积满 SEGMENT_THRESHOLD_CHARS 字且遇句末标点 →
    # 缓冲全量过守卫 → 通过才按闸门节奏放行；命中 → 整轮重写（同 status 事件型 /
    # 警示语主体 / rewrite_limit / trace 格式 / OOC 豁免，不新开分支）；重写通过
    # round_text = v2 Ⅰ替换、耗尽剔命中段接兜底，history/display 与屏面以 v2 为准。
    # 要点：
    #   ① 段级开关默认开（新管线观察期由轮末双保险兜底）；
    #   ② 重写耗尽分支 = 丢弃命中缓冲 + 兜底句（SEGMENT_FALLBACK_TEXT），
    #     屏面 100% 干净的代价 = 叙事偶发缺一口；
    #   ③ 拦段处置 = 整轮重写（重写带语感样本 kp_general【语感示例】）；
    #   ④ 推送节奏 = 闸门式（放行按原 chunk 到达间隔连发，间隔钳帽 SEGMENT_GATE_MAX_GAP）；
    #   ⑤ 工具前奏只丢含工具调用特征的残留（工具名词面/双下划线 token/前奏短语三判据
    #     _seg_hop_is_prelude），纯叙事残留继续走守卫管道；
    #   ⑥ 段级开关并入 CHECK_DISCIPLINE_ENABLED 急停（=0 时段级与 5.5/5.6 同步退场）；
    #   ⑦ 缓冲从未到屏 → 重写产物应当推送；轮末 5.5/5.6 的语义原样保留；
    #   ⑧ 轮末守卫保留（双保险）：段级保屏面实时、轮末保档案面终稿。
    # 边界：分段缓冲不新增检测能力——"带系统词/格式符号的泄漏"从必漏变不漏。
    # 档案面：round_text 累积照旧（含被丢弃的前奏），段级命中处置后以重写产物/兜底句为准。
    "SEGMENT_GUARD_ENABLED": _env_flag("SEGMENT_GUARD_ENABLED", "1"),
    # 段切分阈值（累积输出 ≥ 80 字 且 遇句末标点 → 该段过守卫 → 通过才推）。
    "SEGMENT_THRESHOLD_CHARS": 80,
    # 句末标点集（。？！……；"…" 单字符在集内，"……" 由首字自然覆盖）。
    "SEGMENT_SENTENCE_ENDINGS": ("。", "？", "！", "…"),
    # 闸门放行的 chunk 间隔钳帽（秒）：放行按原 chunk 到达间隔连发，LLM 停顿/网络抖动的
    # 大间隔钳到本值，防放行期观感卡顿。
    "SEGMENT_GATE_MAX_GAP": 0.12,
    # 重写耗尽兜底句。"…" 不在 FORMAT_GUARD_SYMBOLS（省略号明确放行），
    # 兜底句自身永不触发守卫。
    "SEGMENT_FALLBACK_TEXT": "……",

    # ------------------------------------------------------
    # 节十六 · 认知契约（六步机制）
    # ------------------------------------------------------
    # 机制：开局轮拆两相——相一（认知契约）手搭 mini messages（KP 身份核心，不含模组
    # 数据、不走 assemble）触发 AI 宣告「演出开始」；delta 全程引擎内消化物理不到前端。
    # 相二 = 现状开局全流程原样，messages 末尾追加契约交换（AI 看到自己宣告过开演 =
    # 自我锚定，非系统指令注入）。兜底：未检出信号重试 1 次 → 程序注入，永不阻塞开局。
    # 「演出开始」仅作内部身份锚定信号：history 固化但 assemble 白名单不外流 type 标记、
    # display_log 不收、SSE 零新增事件（玩家可见文本零出现）。
    # 纯正向触发语——原拟稿「请只输出四个字」含反向暗示（计数式措辞反而诱导
    # 违规输出），改为直接宣告式祈使。
    "CONTRACT_SIGNAL": "演出开始",
    "CONTRACT_TRIGGER": "（开演确认：请宣告——演出开始）",
    # 检测口径 = 归一化（去空白/标点）后包含信号 + 长度帽——防长叙事文本
    # 恰好含「演出开始」（如剧情台词）被误判为宣告。信号本身 4 字，帽 20 字容短变体
    # （"好的，演出开始"=6、"大幕拉开，演出开始。"=8），叙事规模（50+ 字）恒被拒。
    "CONTRACT_MAX_NORM_LEN": 20,
    # 相一是确定性微任务（输出四字宣告），非叙事生成：低温度降偏离率、小帽控延迟；
    # 偏离/截断均由兜底路径无害化（重试→注入），不会阻塞开局。
    "CONTRACT_TEMP": 0.2,
    "CONTRACT_MAX_TOKENS": 32,
    # 兜底：第一轮未输出信号 → 自动重试 1 次；仍失败 → 程序主动注入。
    "CONTRACT_RETRIES": 1,
}

# ------------------------------------------------------
# 五、待调优参数——中性键（中性键留本文件，实例键在 config.py）
# ------------------------------------------------------
# format_discipline.rewrite_limit：输出守卫重写上限（game_loop 步 5.6 / 段级重写消费，机制参数）
# observability：观测埋点开关与落盘目录（engine/observability.py 消费）
TUNABLE = {
    "format_discipline": {
        # 重写上限（硬上限 2 次，绝不递归；仍违规 → 放行 + trace 留痕）
        "rewrite_limit": 2,
    },
    "observability": {
        # 开关默认开；mock/真实同构
        "enabled": True,
        # 落盘目录（相对引擎根；不入库，见引擎 .gitignore）
        "dir": "logs/observability",
    },
}

# 模块级属性 = 缺省值（与 config.py 的属性访问语义一致；override 只影响 get()）
for _k, _v in _DEFAULTS.items():
    globals()[_k] = _v
del _k, _v

# 模块级 TUNABLE 属性（中性键全集；config.py 合并实例键后重新绑定 config.TUNABLE）
globals()["TUNABLE"] = TUNABLE

# ============================================================
# override 机制（当前无消费方——行为零变化）
# ============================================================
_OVERRIDES: dict = {}


def get(key, default=None):
    """override 优先、缺省表兜底的读取出口（当前无消费方；为实例包覆盖预留）。"""
    return _OVERRIDES.get(key, _DEFAULTS.get(key, default))


def override(key, value):
    """登记实例覆盖值（只影响 get() 读取，不影响模块级属性）。"""
    _OVERRIDES[key] = value


__all__ = [
    # LLM 适配层
    "DEEPSEEK_API_KEY", "LLM_BASE_URL", "LLM_MODEL",
    "LLM_TEMPERATURE", "LLM_MAX_TOKENS",
    "ENGINE_MOCK", "LLM_MAX_RETRIES", "LLM_TIMEOUT", "MAX_TOOL_LOOP",
    # 上下文与状态机制
    "CONTEXT_BUDGET", "HISTORY_MAX_MESSAGES", "CORE_STATE_TYPES", "ENTITY_ID_PREFIX",
    # 路径机制
    "PROMPTS_DIR", "SAVES_DIR",
    # 守卫开关与词表（核心层）
    "SENSITIVE_WORD_SCAN_ENABLED", "SENSITIVE_HARD_MARKERS", "SENSITIVE_HARD_TERMS",
    "SENSITIVE_WARN_WORDS", "CHECK_DISCIPLINE_ENABLED", "FORMAT_GUARD_SYMBOLS",
    # 授权
    "USER_CONSENTS_PATH", "REVIEW_COPY_DIR", "CONSENT_KEY_HASH_LEN",
    # 分段缓冲
    "SEGMENT_GUARD_ENABLED", "SEGMENT_THRESHOLD_CHARS", "SEGMENT_SENTENCE_ENDINGS",
    "SEGMENT_GATE_MAX_GAP", "SEGMENT_FALLBACK_TEXT",
    # 认知契约
    "CONTRACT_SIGNAL", "CONTRACT_TRIGGER", "CONTRACT_MAX_NORM_LEN", "CONTRACT_TEMP",
    "CONTRACT_MAX_TOKENS", "CONTRACT_RETRIES",
    # TUNABLE 中性键 + override 机制
    "TUNABLE", "get", "override",
]

# ---------------------------------------------------------------------------
# 运行时目录在「配置加载处」即建（幂等）
# ---------------------------------------------------------------------------
# 问题：精简包/全量包均不含 saves/ logs/，但存在「自建之前就先列目录」的代码路径
# （session_manager.list_sessions 的 os.listdir、测试的目录断言）。
# 干净解压后直接 FileNotFoundError —— 出厂即跑不起来。
#
# 修法：SAVES_DIR 的**唯一真源**就是本模块（config.py 通过 `from engine.settings
# import *` 取得），故在此处建立，任何 import config / import engine.settings 的
# 消费者都天然拿到已存在的目录，无需各调用点各自兜底。
#
# 纪律：幂等（exist_ok=True）· 失败不抛出但**必须留痕** · 只建目录不建业务文件
for _d in (
    os.path.join(_ROOT, "saves"),
    os.path.join(_ROOT, "logs"),
    # saves/review/：consent_store 的撤回授权审核桶目录，原本**懒创建**——
    # 干净解包后它不存在，首次运行测试时被创建，会让「测试跑完生产 saves/ 零新增」
    # 的断言看到 1 条新增而误报。
    # 预先建成空目录：产品行为等价（空桶=无待审记录），且让「干净解包即三绿」成立。
    os.path.join(_ROOT, "saves", "review"),
):
    try:
        os.makedirs(_d, exist_ok=True)
    except OSError as _e:      # 只读卷 / 权限不足：不阻塞导入，但记录
        import logging as _logging
        _logging.getLogger("shenting.settings").warning(
            "[settings] 运行时目录创建失败（不阻塞导入）：%s（%r）", _d, _e)
del _d
