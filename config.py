"""
AI 跑团引擎 - 实例配置层（COC 叙述形态）
=========================================
config 分层：
  - 中性常量（引擎机制）→ engine/settings.py；本文件 `from engine.settings import *`
    原样转发——对外接口不变、值零变化
  - 本文件保留：COC 实例常量（checker 模型、模组默认开关、TUNABLE 实例键、
    规则/模组路径、服务引导、实例词表、content 采样、测试后门、编剧 AI 开关）
  - env 开关解析统一出口仍走 settings._env_flag（安全极性不变）
"""
import os

from engine.settings import *  # noqa: F401,F403  中性常量 + TUNABLE 中性键 + get/override
from engine.settings import TUNABLE as _TUNABLE_NEUTRAL  # noqa: F401  中性键：format_discipline / observability
from engine.settings import _env_flag  # noqa: F401  实例 env 开关仍走统一出口

# ============================================================
# 零、上下文预算补充——RoundBlueprint 第 6 层 + static 前缀层扩容
# ------------------------------------------------------------
# blueprint：新增第 6 层预算（字符），不改变其余层。
# static：7000→8500→12000（实例层覆盖 settings 中性默认）。基础提示最坏组合 6864
#   （kp_general 5880 + coc_rules 687 + 背景卡 216 + 世界引力 40 + 玩家角色卡 41，
#   段间换行实长 6868）原余量 132 放不下问答回忆块；扩到 8500 给回忆块留位
#   （问答命中 recall_contract 时回忆块从 state 上移到 static 前缀层）。
#   再扩到 12000，保证基础提示 + 回忆块（含 quote）不被 _trim_layer 裁掉。
#   state/scene/tool_result/blueprint/control 预算不变。
#   CONTEXT_BUDGET 是 settings 传入的同一 dict，此处补键/覆盖后
#   config.CONTEXT_BUDGET / engine.context_assembler 都读取到六层预算。
#   + 开关法（回滚：QA_PREFIX_ENABLED=0 / RECALL_QUOTE_ENABLED=0，并恢复
#   static 8500、MAX_LINE_CHARS 120）。
# ============================================================
CONTEXT_BUDGET["blueprint"] = 800
CONTEXT_BUDGET["static"] = 12000

# ============================================================
# 一、LLM 适配层配置（实例部分：checker，COC 归属）
# ============================================================
# 凭空造物对策件二：核查LLM 独立模型与输出小帽。
# LLM_CHECKER_MODEL 缺省回落主模型——强烈建议配置为与主 KP（LLM_MODEL）
# 不同的模型：同模型核查存在 AI-AI 共振风险（核查盲区同源，见 .env.example）。
# stream_chat 新可选参消费点（engine/llm_client.py，缺省=现状向后兼容）。
LLM_CHECKER_MODEL = os.getenv("LLM_CHECKER_MODEL", "") or LLM_MODEL
# 输出上限 160：检出动作后输出形态扩至四支，conflict 轮最坏 ~110 token
# （120 帽下余量 <10% 有截断风险，截断=解析失败=核查漏判）；160=conflict 余量
# 1.45×/actions 余量 1.78×。回退：env 设 LLM_CHECKER_MAX_TOKENS=120 即可，
# 零代码回退。
LLM_CHECKER_MAX_TOKENS = int(os.getenv("LLM_CHECKER_MAX_TOKENS", "160"))

# Step 1.2：错误文案键控注入（COC 侧 KP 口吻原文——核心缺省为中性文案，
# 经 LLMClient(error_hints=ERROR_HINTS) 注入覆盖；三键对应 llm_client raise 点）
ERROR_HINTS = {
    "request_failed": "KP 与神秘学网络断开了联系（API 请求失败），请检查 .env 中的 DEEPSEEK_API_KEY 后重试。",
    "stream_broken": "KP 的叙述被打断了，请重试。",
    "empty_response": "KP 正在整理思绪，请再说一次或稍后重试。",
}

# ============================================================
# 四、模块默认开关（开关法）——键=26 个 COC 模块，实例归属
# 运行时可通过 Web 面板 / API 切换，此处为初始默认值。
# 词表代语义已关闭：疲惫/情绪/话题/离谱由 AI 读语义自判，
# player_state_awareness / emotional_response / absurdity_check 默认关；模块代码与
# 开关保留，API/面板可随时开回（开关法）。timing_judgment 在伴侣侧类默认已 False。
# ============================================================
MODULE_DEFAULTS = {
    "module_config_parser": True,   # 6.1 模组配置解析
    "check_trigger":        True,   # 7.15 检定触发
    "structured_extraction": True,  # 6.8 结构化提取 v2（三级提取+合法性校验）
    "entity_whitelist":     True,   # 13   实体白名单
    "time_flow":            True,   # 6.2  时间流管理（简化版）
    # ---- 叙事模块（主题一致性 / 线索链 / 混沌种子）----
    "theme_consistency":    True,   # 7.15 主题一致性（氛围词）
    "clue_chain":           True,   # 6.3  线索链管理（网状触发+反线索）
    "chaos_seed":           True,   # 6.6  混沌种子
    # ---- 世界与玩家模块（暗流 / 重大变故 / 行为印记）----
    "undercurrent":         True,   # 6.5  暗流涌动
    "major_event":          True,   # 6.4  重大变故（状态机）
    "player_imprint":       True,   # 八   玩家行为印记
    # ---- NPC 与玩家行为模块（行为决策 / 状态感知 / 拟态 / 假面 / 离谱检定）----
    "npc_behavior":         True,   # 7.1  NPC 行为决策（双层架构）
    "player_state_awareness": False, # 7.10 玩家状态感知（默认关：词表代语义→AI 自判；可 API 开）
    "personality_mimicry":  True,   # 7.2  性格拟态
    # 用户裁定「性格假面是最初给 KP 的设想，暂时封存」→ 显式关闭（开关法）。
    # 标记协议下骰点在程序侧结算，本模块只监听 coc__check/coc__san_check 工具结果，
    # 默认配置下永远不触发。代码与逻辑保留（只关不删），恢复条件见模块文件头。
    "personality_mask":     False,  # 7.3  性格假面（封存中；恢复：改 True 或改监听点）
    "absurdity_check":      False,  # 7.6  离谱行为检定（默认关：同上）
    # ---- 社交与情绪模块（社交默契 / 情感回应 / 威胁节奏 / 野性反转 / 人格剪影 / 标签沉底）----
    "social_rapport":       True,   # 7.7  社交默契
    "emotional_response":   False,  # 7.8  情感回应（默认关：同上）
    "threat_rhythm":        True,   # 7.9  威胁评估与节奏控制
    "wild_reversal":        True,   # 7.11 野性反转
    "persona_silhouette":   True,   # 7.12 人格剪影
    "tag_settling":         True,   # 7.4/5 性格底色与标签沉底
    # ---- 世界模块（地基切片 / 世界更新 / 自洽性检测）----
    "world_foundation_slice": True, # 6.7  世界地基切片
    "world_update":         True,   # 6.10 世界更新
    "consistency_check":    True,   # 十二 世界自洽性检测
    # ---- 记录模块（接触记录）----
    "contact_log":          True,   # 接触记录（谁在何时接触了什么；供后续模块消费）
}

# ============================================================
# 四之一、NPC 行为首触发解锁开关
# 背景：npc_behavior.on_player_input 原先把 `if not store: return` 放在最前，而
#   「请调用 gen__update_npc_state」的常驻提示在 return 之后 → 没有 store 就永远
#   收不到提示 → 永远不调工具 → 永远没有 store（首触发自锁）。
# 开（1，缺省）：常驻提示先于 early return 无条件注入；store 后台速览仍在 return
#   之后（store 空时先靠提示让 AI 调用工具产生 store）。
# 关（0，显式回退）：逐字走原顺序（速览 → 提示，且在早退之后），行为零变化。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
# ============================================================
NPC_BEHAVIOR_UNLOCK = _env_flag("NPC_BEHAVIOR_UNLOCK", "1")

# ============================================================
# 五、可调参数（数值仅占位，开发阶段调优）
# TUNABLE 按键劈（Step 1.1 已拍）：中性键（format_discipline / observability）在
# engine/settings.py；下列实例键（COC）在本文件，合并后 config.TUNABLE 对外。
# ============================================================
TUNABLE = {
    **_TUNABLE_NEUTRAL,

    # --- 检定触发（7.15）---
    "check_trigger": {
        # 频率兜底：连续 N 轮无检定且有实质行动 → 注入温和提醒
        "frequency_reminder_rounds": 4,
        # 解读类检定清单：失败时加严（只能描述可观察行为，不得给出心理判断）
        # 覆盖所有解读类检定：新增解读类技能时在此扩充
        "interpretive_skills": ["心理学", "精神分析"],
        # 第 2 层精确词表：独立为词表件（TRIGGER_WORDS；词表值见
        # coc/trigger_words.py，值不动）；
        # 旧 keyword_map 正则表随【检定铁律】原设计作废删除
    },

    # --- 检定纪律（第 3/4 层：输出校验 + 重写上限）---
    "check_discipline": {
        # 第 3 层结果判词句式（词表入 TUNABLE）：完整短语包含匹配；
        # 不匹配单字"成功/失败"（误伤率高，不做）；不检测语义（漏过，接受）
        "result_phrases": ["你成功了", "你失败了", "检定通过", "检定失败", "大成功", "大失败"],
        # 骰值自编句式："骰出[数字]"（字面匹配：骰出后紧跟数字，允许空白；
        # "骰出了 45"类变体漏过=接受，不检测语义）
        "dice_pattern": r"骰出\s*\d+",
        # 第 4 层重写上限（硬上限 2 次，绝不递归；仍违规 → 放行 + trace 留痕）
        "rewrite_limit": 2,
    },

    # --- 时间流管理（6.2 简化版）---
    "time_flow": {
        # 颗粒度：半天/晚上 三时段制（颗粒度半天或 2-3 小时）
        "slots": ["清晨", "上午", "下午", "傍晚", "夜间"],
        # 不再预设起始日期/年份（原 start_date="1925年10月12日 星期一" 已删）——
        # clock 只记「第 N 天 + 时段」；年份/季节由 AI 按需经 gen__note_time_context
        # 写入 year_note/season（各 12 字符钳帽），玩家所选年代不再被硬编码日期覆盖。
        # 工具写入钳帽上限（"民国十七年"/"1980年代" 富余）
        "note_context_max_chars": 12,
        # 实质行动启发词：只用于提示/留痕，不再由程序兜底推进时间（输入不构成事实；
        # 删单字「去」——「进去/出去/过去」不再误判为移动）
        "substantial_keywords": r"前往|进入|离开|移动|搜索|调查|翻找|询问|对话|战斗|潜入|开车|步行",
        # 连续短行动上限：连续 N 轮短行动后强制视为实质行动，防止时间停滞
        "brief_action_limit": 3,
        # 时间推进规则：短距离移动 0 时段（brief）；中距离 1 时段（substantial）；
        # 长距离共 2 时段（long_travel，分轮推进）；单次行动（每轮）最多消耗 1 时段（程序护栏）
        "long_travel_cost": 2,
        "max_advance_per_round": 1,
    },

    # --- 实体白名单（13）---
    "entity_whitelist": {
        # 白名单单条实体描述最大字符数
        "max_desc_chars": 40,
    },

    # --- trunk 工具（COC 规则专属）---
    "trunk": {
        # trunk__add_possession 物品名单次长度帽（字符）：超帽拒（返回 error）。
        # 参照 entity_whitelist.max_desc_chars=40 同款 TUNABLE 配置化模式；
        # 同族 acquire_item 是 [:20] 截断姿势（structured_extraction），本件按
        # 判据取「拒」不截断（超长名不静默变形入栏）。
        "possession_name_max_chars": 40,
        # 物品栏总量帽（件）：栏满后新增拒。收口两处膨胀面——fact_sheet 物品行
        # （engine/narrative/fact_sheet.py 全量拼接注入）+ query_pc_profile('all')
        # 全量回传；建卡面 possessions_max=15（character_setup）的运行时对照帽。
        "possessions_max_items": 30,
    },

    # --- 切态检测确认 ---
    "switch_confirm": {
        # cooldown 冷却轮数（按设计正文缺省）：注入轮 N
        # 后 N+1（冷却 1 轮）内不重复注入，N+2 起连续命中可再注——"上限每 2 轮
        # 1 次"语义。判据式：round_now - last_inject_round > cooldown_rounds。
        # 存 switch_confirm.last_inject_round（typed_data·cooldown 消费面）。
        "cooldown_rounds": 1,
    },

    # --- 模组配置解析（6.1）---
    "module_config_parser": {
        # 混沌种子与基调联动范围（6.1/6.6；由 chaos_seed 模块消费）
        "tone_seed_ranges": {
            "轻松": [0, 2000],
            "常规": [0, 9999],
            "诡异": [8000, 9999],
        },
    },

    # --- 结构化提取 v2（6.8 + 来源合法性校验）---
    "structured_extraction": {
        # 单轮最多登记实体数，防止实体爆炸
        "max_entities_per_round": 3,
        # 待确认实体升级为正式实体所需引用次数
        "upgrade_references": 2,
        # 临时记忆/待确认实体存活轮数（近似"当前模组有效"）
        "temp_ttl_rounds": 40,
        # 内容记录单轮上限
        "max_contents_per_round": 3,
        # 硬性提取：拾取/交互物品关键词（第一级）
        "hard_item_words": r"捡起|拿起|拾取|收起|放进|夺过|揣进|带走|塞进包|收入行囊",
        # 硬性提取：可追踪信息关键词 → 内容提取
        "content_words": r"地址|密码|日期|坐标|电话|门牌|留言|署名|缩写|名单|暗号",
        # 合法获取行为动词（物品统一获取路径·前置校验）
        "acquire_verbs": r"捡|拿|收起|拾|夺|抢|买|偷|翻出|搜出|接过|收下|带走|找到",
        # AI 给 NPC 命名的叙事模式（硬性提取：NPC 命名必须登记）
        "npc_naming_pattern": r"(?:名叫|叫做|取名叫|自称|这位是|他就是|她就是|那人自称|老头自称|对方报上名字)",
        # 已出场 NPC 提前登记：叙事中出现未登记 NPC 指称（泛称/身份词）→ 轮末提醒下轮登记
        # （仅提醒首次出现的指称，跨轮去重；清单可扩充）
        "npc_reference_pattern": (r"(?:老板娘|老板|掌柜|伙计|店员|侍者|女仆|管家|门房|邮差|司机|车夫|"
                                  r"医生|护士|警员|巡警|警长|侦探|教授|神父|牧师|水手|渔夫|守塔人|"
                                  r"灯塔看守|乞丐|老人|老妇人|老太太|老先生|老头|妇人|少年|少女|"
                                  r"孩子|小孩|青年|房东|房客)"),
    },

    # --- 主题一致性（7.15）---
    "theme_consistency": {
        "reminder_interval": 6,        # 氛围词提醒间隔轮数
    },

    # --- 线索链管理（6.3）---
    "clue_chain": {
        "max_clues_per_round": 2,      # 单轮线索登记上限（防线索倾倒）
        "board_max_lines": 12,         # 线索板注入最大条数
    },

    # --- 混沌种子（6.6）---
    "chaos_seed": {
        "deviation_probability": 0.01, # 偏离概率（第十四章）
    },

    # --- 暗流涌动（6.5）---
    "undercurrent": {
        "base_gain": 2.0,              # 每轮基础压力积聚
        "check_bonus": 1.5,            # 本轮有检定时额外积聚（调查加热）
        "counter_clue_bonus": 2.0,     # 存在暗流因子反线索时的额外积聚
        "reveal_threshold": 30,        # 主动关注揭示的最低压力
        "reveal_cost": 15,             # 揭示一次消耗的压力
        "flavor_chance": 0.12,         # 每轮微小随机风味触发概率
        # 微小随机风味素材（不触发事件，仅作氛围，6.5"暗流风味"）
        "flavor_pool": [
            "某扇窗在无风时晃了一下",
            "楼下的狗整夜没叫——平时它最警觉",
            "报纸角落一则失踪启事被雨水泡开了一半",
            "鱼市今天少了一半摊位，没人说为什么",
            "教堂的钟比平时晚响了半分钟",
            "隔壁的房客退了房，家具都没要",
        ],
        # 主动揭示时的环境素材池（与反线索素材合并抽取）
        "ambient_pool": [
            "酒馆伙计抱怨最近夜里总有人往码头去",
            "药房的红药水销量突然翻了三倍",
            "警察局的人最近不愿谈夜班巡逻的事",
            "海边捡到的浮标上有不属于任何渔船的记号",
        ],
    },

    # --- 重大变故（6.4）---
    "major_event": {
        "premonition_rounds": 2,       # 预兆最短持续轮数
        "burst_pressure": 70,          # 暗流压力达到即提前爆发
        "passive_pressure": 85,        # 被动触发：压力临界，提示 AI 申报
        "burst_duration": 1,           # 爆发持续轮数
        "settle_rounds": 2,            # 收束持续轮数
        "cooldown_rounds": 6,          # 收束后冷却轮数
        "opposition_probability": 0.15,# 对立效果概率（低概率、有预兆、留余地）
    },

    # --- 离谱行为检定（7.6）---
    "absurdity_check": {
        "allow_probability": 0.05,     # 允许概率（约 5%）
        "deviation_multiplier": 5.0,   # 混沌种子偏离时放大（联动）
        "tone_multiplier": {"轻松": 2.0, "常规": 1.0, "诡异": 1.0},
        "max_probability": 0.6,
        "keywords": r"内裤|穿在|当作.{0,4}穿|吃掉|吞下|舔|烧掉|烧了它|砸碎|撒尿|粪便|扮鬼脸|学动物叫|裸奔|倒立行走|用嘴叼",
    },

    # --- 玩家行为印记（八）---
    "player_imprint": {
        "aging_low_rounds": 30,        # 低重要性老化轮数
        "aging_mid_rounds": 60,        # 中重要性老化轮数（接口预留）
        "world_verbs": r"摧毁|烧毁|杀死|献祭|引爆|公开|埋葬|拆毁|放走|释放|凿沉",
        "max_log": 200,
    },

    # --- NPC 行为决策（7.1）---
    "npc_behavior": {
        "granularity_threshold": 3,    # 互动次数达到即高粒度
        "history_len": 10,             # 关系演变轨迹长度
        "rumor_cap": 5,                # 每 NPC 传闻上限（传播规则可调）
        "dormant_after_rounds": 12,    # N 轮未出场进入休眠降频
        "brief_npc_count": 3,          # 每轮注入后台速览的 NPC 上限
    },

    # --- 玩家状态感知（7.10）---
    "player_state_awareness": {
        "repeat_hint_threshold": 2,    # 重复 N 次 → 信息缺口提示
        "delinquent_threshold": 3,     # 重复 N 次 → 刁民确认（世界回应）
        "fatigue_words": r"累了|休息一下|今天到这|先到这|改天|下次再玩|困了|玩不动",
        "pc_rest_words": r"睡一觉|睡下|躺下休息|打个盹|休息到天亮",
        "improv_words": r"即兴|突然想|不如试试|灵机一动|鬼点子|整活|恶搞",
        "short_input_len": 4,          # 连续超短输入 → 投入度下降信号
        "short_streak_threshold": 3,
    },

    # --- 社交默契（7.7）---
    "social_rapport": {
        "trigger_level": 2,            # 共享事件数达到即可能触发默契识别
    },

    # --- 情感回应（7.8）---
    "emotional_response": {
        "emotion_lexicon": {
            "恐惧": r"怕|吓|恐惧|害怕|发毛|毛骨悚然|头皮发麻",
            "愤怒": r"怒|火大|可恶|混蛋|忍无可忍|气死",
            "悲伤": r"难过|伤心|悲伤|可惜|遗憾|心疼",
            "兴奋": r"有趣|刺激|兴奋|来劲|走起|刺激",
        },
    },

    # --- 威胁评估与节奏控制（7.9）---
    "threat_rhythm": {
        "pressure_level": 50,          # 暗流压力贡献危机等级的阈值
        "low_ratio": 0.5,              # HP/SAN 低于该比例贡献危机等级
    },

    # --- 野性反转（7.11）---
    "wild_reversal": {
        "stall_rounds": 4,             # 连续 N 轮无进展视为停滞
        "cooldown_rounds": 8,          # 两次反转最小间隔
        "base_chance": 0.5,
        "tone_chance": {"轻松": -0.2, "常规": 0.0, "诡异": 0.2},  # KP 标签联动（以基调近似承载）
    },

    # --- 人格剪影（7.12）---
    "persona_silhouette": {
        # 矛盾标签对（冲突面检测；同时供世界自洽性标签冲突检测复用）
        "conflict_pairs": [["热情", "冷漠"], ["慷慨", "贪婪"], ["勇敢", "怯懦"],
                           ["诚实", "狡诈"], ["谨慎", "鲁莽"]],
    },

    # --- 性格假面（7.3）---
    "personality_mask": {
        # 检定失败后注入「先扬后抑」假面的概率（程序掷骰；默认 0.35）。
        # 与离谱行为检定同构：触发→程序掷骰→结果注入→AI 演（程序只决定是否走假面，不决定演法）。
        # 1.0 = 必然注入（重构前旧版行为）；0 = 永不注入（假面休眠）。
        "mask_probability": 0.35,
    },

    # --- 标签沉底（7.4/7.5）---
    "tag_settling": {
        "settle_interval": 10,         # 沉底结算周期（轮，对应"每三个月"的游戏内换算）
        "settle_min_entities": 2,      # 标签出现在>=N个实体上视为高频
    },

    # --- 世界更新（6.10）---
    "world_update": {
        "interval": 5,                 # 行为印记压缩写入地基的周期（轮）
    },

    # --- 世界地基切片（6.7/十）---
    "world_foundation_slice": {
        "query_max_results": 8,
    },

    # --- 世界引力源（方向出口；只给方向不给内容）---
    "gravity_reader": {
        # 混合类并行方向上限（最多 2 条，不描述关系）
        "hybrid_max_dirs": 2,
        # 目标导向方向中 core_goal 摘录上限（控引力段总预算 50-100 字符）
        "goal_desc_chars": 18,
    },

    # --- NPC 位置字段（最后已知位置账本；谁在场从 AI/玩家手里收回到数据层）---
    "npc_location": {
        # 注入节奏：每 (N+1) 轮周期性注入（1=隔 1 轮注一次=每 2 轮；0=仅事件必注）；
        # 事件必注=任一记录 last_updated_round >= 本轮-1（登记/离场/重现的下一轮必见）
        "inject_interval": 1,
        # 在场行注入字符硬帽（超帽先丢【下落不明】行，仍超截名字列表）
        "max_inject_chars": 120,
        # 单轮 NPC 离场标记上限（防 AI 刷 gen__npc_depart；每轮 on_player_input 复位）
        "max_depart_per_round": 2,
    },

    # --- 性格池（NPC 五维底色；抽取=转正/直登一刻一抽定终身，改状态不改池）---
    "personality_pool": {
        # 前台窗口：最近 N 轮内叙事提及过 → 前台（注五维判断倾向）；超窗/无记录=后台（只注位置）
        "interact_window": 5,
    },

    # --- 事实清单红线层（时间/地点/在场/物品四项事实每轮尾插，五层管道外物理不可裁）---
    "fact_sheet": {
        # 地点钳帽（16 字：地名自然长度，「上海法租界霞飞路」类不截断；
        # 仅 gen__note_location 写入时钳制，读面不重复处理）
        "place_max_chars": 16,
        # 在场行名单字符帽（沿用 npc_location.max_inject_chars 语义：超帽截名单加 …）
        "present_max_chars": 120,
    },

    # --- OOC 轮注入集分离（OOC 轮只注 KP 身份头部+OOC 守则；
    #     场景行移除与事实清单去重，位置段保留 OOC 可见；IC 轮注入逐字不动）---
    "ooc_injection": {
        # KP 身份头部 = kp_general 前言（首句）恒注 + 下列节（按【节头】名切分，文件零改动）
        "identity_sections": ["身份与表达"],
        # OOC 守则节：场外发言（含视角句）+ 追问应对（OOC 高发区防泄漏纪律，必须随行）
        "sections": ["场外发言", "被追问系统相关问题的标准应对"],
    },

    # --- 创卡身份步（性格/携带物气泡化；上限配置化，经 /api/character/roll 下发前端）---
    "creation_ui": {
        "traits_max": 8,          # 性格标签气泡上限
        "trait_max_chars": 16,    # 单个标签字符帽
        "possessions_max": 15,    # 携带物气泡上限（初始两件预填可删可改）
        "item_max_chars": 20,     # 单件名称字符帽
    },

    # --- 审卡器（创卡期人物卡+携带物审核）---
    "reviewer": {
        # module_id/档案 name 命中 → 审卡者=该模组主持人身份（身份素材取档案 name/tone/world_setting）
        # 测试词：仅 engine/reviewer.py mock 分支消费（用户补充①）；生产 prompt 零出现，真实判定走语义
        "mock_block_word": "违禁品",
    },

    # --- 事实核查器（reviewer 同族纪律）---
    "fact_checker": {
        # 测试词：仅 engine/fact_checker.py mock 分支消费（reviewer 同款纪律：
        # 生产 prompt 零测试词——提示词为用户终稿逐字，不得掺测试词）
        "mock_conflict_word": "凭空掏出",
    },
}

# ============================================================
# 六、COC 规则 / 模组配置 / 身份池 / 服务引导路径（实例归属）
# ============================================================
# COC 规则配置文件路径（技能列表、检定参数走配置文件）——rules_engine 归属 COC ZIP
COC_RULES_PATH = os.path.join(os.path.dirname(__file__), "rules", "coc.json")
# 沙盒模组配置（实例内容）
SANDBOX_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "scenarios", "sandbox.json")
# KP 身份池目录（读取函数 engine/kp_pool.py）——kp_pool 归属 COC ZIP
KP_POOL_DIR = os.path.join(os.path.dirname(__file__), "config", "kp_pool")
# Web 静态资源目录（唯一消费：main.py L586 静态挂载——COC 入口服务引导）
WEB_DIR = os.path.join(os.path.dirname(__file__), "web")

# ============================================================
# 每日限流（取代邀请码机制）：按客户端 IP 计「每日发言次数」，落盘 saves/_ratelimit.json，
#   跨天清零；只对 POST 且命中 main.py _LIMITED_PREFIXES 的请求计数。
# ============================================================

# 每日限额（engine/daily_limit.py 读取）。
# 长程测试执行期间不限，故默认关闭。
# 缺省 0（测试阶段不限）；恢复限流时在 .env 设 DAILY_LIMIT=200 等正整数。
try:
    DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "0") or "0")
except ValueError:
    DAILY_LIMIT = 0

# 服务端口（唯一消费：main.py 启动引导——COC 入口）
# 安全默认：默认只绑本机回环，默认不出网；
# 外网部署时显式设 SERVER_HOST=0.0.0.0（见 .env.example 注释）。
SERVER_HOST = os.getenv("SERVER_HOST", "127.0.0.1")
SERVER_PORT = int(os.getenv("SERVER_PORT", "8000"))

# ============================================================
# 七、客户端模式响应过滤（默认开启）
# ——实现面在 COC 入口 main.py（SSE 过滤 + 回放 API），实例归属
# ============================================================
# /api/chat SSE 与存档回放 API（/api/session/{id}）按白名单过滤响应：
#   保留：narrative(delta) / visible_state(round_end.state 角色卡字段) /
#         visible_checks（coc__ 检定卡 + gen__advance_time 时间推进卡，全量透传）/
#         徽标喂点（gen__register_entity/register_content/acquire_item、trunk__add_possession
#         仅名字过网 stub:true，实体/物品内容不出网，前端只点亮侧栏徽标）/
#         ui_events(status/done/error)；
#   剔除：执行轨迹(trace) / 五层调试视图(layers) / 模块健康报告(module_health) /
#         其余 gen__·trunk__ 工具事件（原始 args/result，含 GM 专属内容）。
# 开关极性（安全默认，统一出口）：仅显式 0/false/no 关闭；1/true/yes 开启；
# 未设 = 各自默认；非法值 = 警告 print + 按开启处理（安全极性，_env_flag 统一出口）。
# 本地调试轨迹观测时显式 RESPONSE_FILTER_ENABLED=0。
# 过滤是响应出口行为，存档本体不被回写。
RESPONSE_FILTER_ENABLED = _env_flag("RESPONSE_FILTER_ENABLED", "1")

# 回声截断守卫——跳续写复读形态
# （4/60 根因面）保旧截新。缺省开；SEGMENT_ECHO_GUARD=0 回退
# （回声与草稿重写统一走件一「丢旧保新」现行语义）。
SEGMENT_ECHO_GUARD = _env_flag("SEGMENT_ECHO_GUARD", "1")
# 短句盲区兜底：设 0 回退到旧行为
SEGMENT_ECHO_SHORT = _env_flag("SEGMENT_ECHO_SHORT", "1")

# ============================================================
# 八、AI 输出敏感词检测——实例词表（26 蛇形模块名=实例）
# ============================================================
# H 级-蛇形模块名清单：全部 26 个注册模块的 snake_case 名（=config.MODULE_DEFAULTS 键）。
# 蛇形命名在中文叙事中零自然出现（零误伤）；中文模块名（人格剪影/性格拟态/暗流等）**不收**——
# 玩家可能主动聊起，会误伤。module_config_parser 同时被 module_ 前缀覆盖（双命中无害，审计信息更全）。
SENSITIVE_HARD_MODULES = (
    "absurdity_check", "chaos_seed", "check_trigger", "clue_chain", "consistency_check",
    "contact_log",
    "emotional_response", "entity_whitelist", "major_event", "module_config_parser",
    "npc_behavior", "persona_silhouette", "personality_mask", "personality_mimicry",
    "player_imprint", "player_state_awareness", "social_rapport", "structured_extraction",
    "tag_settling", "theme_consistency", "threat_rhythm", "time_flow", "undercurrent",
    "wild_reversal", "world_foundation_slice", "world_update",
)

# ============================================================
# 十一、content 采样日志（CoT 泄露排查——只读旁路）
# ——L2 llm_client 归属：content 采样=实例策略（Step 1.2 随采样块剥离）
# ============================================================
# 背景：真机叙事偶发混入模型自我规划文本（「让我调用…」类）。内部诊断结论：
# 该类文本走 content 字段的
# 「工具调用前奏」（DeepSeek V3 合流期新行为），非 reasoning_content 字段
# ——llm_client 从不读取该字段，字段路径天然丢弃。本日志在每次真实流式
# 响应结束后采样 content 段落盘，供真机统计泄漏频率/轮型/形态，再定治法。
# 纪律：不改 content 处理逻辑（拼接/yield 语义零改动，只在
# 正常出口追加采样）；不入上下文；写失败静默（诊断绝不阻塞主流程）；
# mock 跳过（脚本化文本无样本价值，回归 13 套件零噪音）。
CONTENT_SAMPLE_ENABLED = _env_flag("CONTENT_SAMPLE_ENABLED", "0")
# 日志文件（引擎根相对；logs/ 已在 .gitignore 不入库）
CONTENT_SAMPLE_LOG_PATH = os.path.join(os.path.dirname(__file__), "logs", "content_samples.log")
# head 字段截取长度（前 200 字符）
CONTENT_SAMPLE_HEAD_CHARS = 200
# CoT 特征词（七条原样；英文统一小写存，匹配时对全文 lower 后子串查找）
CONTENT_SAMPLE_COT_PATTERNS = (
    "我需要调用", "让我调用", "让我重新", "让我正式",
    "but i need to", "let me re-", "i should first",
)

# ============================================================
# 十二、测试者命令开关（Mock 检定入口）——COC 检定后门
# ============================================================
# //mock: skill=<名> diff=<难度> roll=<点数> —— 强制下一次 coc__check 骰值（测试专用后门，
# 命令层实现见 engine/game_loop.py 注释）。
# 极性说明：故意不走 _env_flag——该函数的非法值安全极性=开启（为过滤/纪律/扫描类保护开关
# 设计）；本开关是测试后门，非法值宁关不开，未设/非法一律按关闭处理（默认 0）。
TEST_MOCK_CHECK = os.getenv("TEST_MOCK_CHECK", "0").strip().lower() in ("1", "true", "yes")

# ============================================================
# 十四、编剧 AI / 模块编译器——COC 归属（screenwriter）
# ============================================================
# 编剧 AI 与 KP 隔离（类比 AI 对话新窗口）：编剧侧产出结构化剧情 schema
# （九字段），经模块编译器编译为引擎模组配置供 KP 剧情前瞻。
# 当前模块编译器未落地（无实现文件、不注册 MODULE_CLASSES）；本开关默认 0
# （关）＝现状零行为。任何实现落地前须另走影响面报告四步流程 + 逐点确认。
MODULE_COMPILER_ENABLED = _env_flag("MODULE_COMPILER_ENABLED", "0")

# ============================================================
# 十五、M2 实例注册表（多实例挂载）——COC 实例配置层
# ============================================================
# 形态：{instance_id: {persona, saves_root, modules, kind}} ——「角色 + L2 实例配置」的
# 声明单源（多实例挂载设计报告 §三 前置①）：
#   persona    实例级 KP 身份（config/kp_pool 池内名，或提示词文件路径；
#              缺省不设 = 共用 prompts/kp_general.txt）
#   saves_root 实例档池路径（显式优先；缺省派生：default 实例 → config.SAVES_DIR
#              全局池〔存量档零搬家〕；其余实例 → saves/<instance_id>/ 子目录约定）
#   modules    实例级模块开关表 {模块名: bool}（缺省不设 = 全走 MODULE_DEFAULTS）
# 缺省 = 单实例兜底：{"default": {}} 与引入多实例前行为逐字节等价（零回归通道）——
# 现役前端不传实例标识 → 旧路由读 default 实例（向后兼容硬要求）。
# 实例标识路由：/api/i/<instance_id>/...（main.py 路由参数化通道）。
INSTANCES = {
    "default": {},   # 单实例形态：saves 走全局缺省池·persona 共用·开关全走 MODULE_DEFAULTS
}

# ============================================================
# 十六、骰子物理化·本轮结束版——COC 交棒开关
# ------------------------------------------------------------
# COC_DICE_PAUSE=1（缺省）= 交棒：KP 调用 coc__offer_dice 把骰子交给玩家后，
#   **本轮立即结束**（SSE 发 check_request，不续写）；玩家点骰子 →
#   POST /api/check/resolve → 服务端掷骰 → 结果作为 user 消息注入 → 自动开下一轮。
#   实现：coc/dice_offer.py（工具/落档/掷骰）+ engine/game_loop.py（断轮/续轮）+
#         main.py（/api/check/resolve）+ web/js（中央骰子模态）。
# COC_DICE_PAUSE=0 = 回退：coc__offer_dice 退化为**直接掷**（返回与 coc__check
#   同形的 roll/skill_value/success_level/success/hint），无 pending、无
#   check_request、本轮照常续写 —— 即交棒前的旧行为（零新概念）。
# 极性：交棒是产品默认行为 → 走 _env_flag（非法值按开启处理）；回退需显式 0。
COC_DICE_PAUSE = _env_flag("COC_DICE_PAUSE", "1")

# 暂停模式下对 KP 隐藏/禁用的两件直检工具：
# COC_DICE_PAUSE=1 时 KP 生成轮的工具菜单剔除这两件——KP 不再自己掷，检定只走
# 交棒（OOC 标记 / coc__offer_dice）。只作用于 KP 生成轮菜单（engine/game_loop.py
# kp_tools）；网关注册表与 gateway.execute 直调一概不动（程序侧对账/回检/门禁照旧，
# 分工原则：程序管客观是否、AI 判断权保留）。COC_DICE_PAUSE=0 → 两件在菜单，
# 旧行为逐字不变（开关法）。
COC_DICE_PAUSE_HIDDEN_TOOLS = ("coc__check", "coc__san_check")

# ============================================================
# 十七、骰子交接·标记协议——开关
# ------------------------------------------------------------
# COC_DICE_MARKER=1（缺省）= 标记协议：KP 在叙事末尾另起一行写固定标记
#   「骰子给你」＝交棒；引擎流式扫描命中即截断（标记及之后不写 history、
#   不进 display、不推客户端），本轮结束；再由**第二段独立请求**只问 JSON
#   参数（skill/difficulty/count/reason，temperature=0、max_tokens=120），
#   参数有效 → pending 落档 → SSE check_request → 前端骰子（§三 沿用既有实现）。
# COC_DICE_MARKER=0 = 关闭标记扫描：标记当普通叙事上屏、不发参数请求；
#   旧的 coc__offer_dice 工具协议照旧可用（配合旧版提示词即完全旧行为）。
#   与 COC_DICE_PAUSE=0（直接掷）相互独立。
COC_DICE_MARKER = _env_flag("COC_DICE_MARKER", "1")

# ------------------------------------------------------------
# DICE_MARKER_PARAMS=1 = 标记带参 + 四步程序兜底
#   「KP 说骰点，那必须程序接上，这是权威性」。
#   ① 标记带参：`//骰子给你 <技能> <难度>`（技能取自 rules/coc.json 封闭表，
#      含属性 LUK/幸运；难度常规/困难/极难、缺省常规；全/半角斜线、空白容忍；
#      裸标记仍接受，走兜底）；
#   ② 无参 → 标记所在句 + 前一句，技能表最长子串匹配；
#   ③ 仍无 → 本轮行动动词映射（coc/trigger_words.py TRIGGER_WORDS + 交棒补充动词）；
#   ④ 仍无 → 幸运（LUK）检定（trace handoff_forced="luck"）——**必须掷**，
#      不设“不掷”的出口（权威性优先于准确性）。
#   开时**不再发第二段 LLM 参数请求**（temp=0/max_tokens=120 的 param 协议函数
#   保留但不再被调用），也**不再注册** coc__offer_dice（工具代码保留，回退可用）。
# DICE_MARKER_PARAMS=0（缺省）= 现状：裸标记 → 第二次 LLM 请求反推参数。
DICE_MARKER_PARAMS = _env_flag("DICE_MARKER_PARAMS", "0")

# ------------------------------------------------------------
# OUTPUT_INTERNAL_STRIP=1 = KP 输出侧剥离内部字符（删魔术原则后出现数值直出 ≠
#   保留魔术原则，要做的是程序在输出侧截断内部字符；KP 偶尔复述骰点数值属允许
#   的「硅基风味」）。
#   开时，KP 文本落 history/display/SSE 之前剥掉：① 骰点结果协议串
#   `（骰点结果：…）请继续。`；② 注入标签整行（【自洽性提示灯】/【暗流风味】/
#   【质感】/【暗流】/【节律】/【底噪】）；③ 工具名（gen__/trunk__/coc__ 与裸名）；
#   ④ 字段赋值（priority=4 等）。**数字与技能名/等级词一律保留**。
#   实现：engine/output_internal_strip.py（engine 内件，零 coc import）。
# OUTPUT_INTERNAL_STRIP=0（缺省）= 不调用剥离件 = 输出逐字节不变；
#   开关法：本模块必须能靠 0 禁用而不留痕。
OUTPUT_INTERNAL_STRIP = _env_flag("OUTPUT_INTERNAL_STRIP", "0")

# ============================================================
# 十八、骰子交接·草稿 + 语义回检裁断——开关
# ------------------------------------------------------------
# COC_DICE_RECHECK=1（缺省）= 回检模式（取代标记协议的“交棒”层）：
#   ① 第一轮主 KP 写**完整草稿**（不要求标记、不中途截断、也不要求停笔）——
#      引擎把整段草稿收在缓冲里，一个字都不外发（否则裁断要丢的内容已经泄漏）；
#   ② 第二轮同模型 temperature=0 只做语义判断，输出
#      {"handoff", "cut_quote", "skill", "difficulty", "count", "resume_hint"}；
#   ③ 裁断：handoff=false → 草稿原样输出；true → 在 cut_quote **所在句的句末**
#      截断，之前保留、之后全部丢弃（含模型自己写的结果）；判断文本不进
#      history/display；
#   ④ 骰点/check_resolve/注入下一轮沿用 COC_DICE_PAUSE 既有实现（resume_hint 附在
#      注入消息里）。
#   该模式下标记扫描关闭（prompt 换 `prompts/kp_general_recheck.txt`），
#   交棒只由第二轮语义判定 + 裁断决定。
# COC_DICE_RECHECK=0（显式回退）= 关闭回检层：标记协议（COC_DICE_MARKER=1）照旧。
#   显式 env=0 保留逐字回退（开关法）。
COC_DICE_RECHECK = _env_flag("COC_DICE_RECHECK", "1")

# ============================================================
# 十九、属性变动前置检定门禁——开关
# ------------------------------------------------------------
# COC_ATTR_GATE=1 = 门禁生效：HP/SAN/物品三类状态的写入工具，执行前先查
#   「本轮检定登记表」（coc/attr_gate.py round_checks）——类型匹配才放行；
#   没有匹配结果就拒绝（blocked=true, need=check），并按既有骰子协议
#   落 pending + 发 check_request（玩家掷完、骰点结果注入下一轮，AI 再入账）。
#   物品类在无匹配检定时先问 AI 分类器（严格 JSON：
#   {"class":"ordinary|requires_check","reason":"..."}）——ordinary 放行、
#   requires_check 拒绝弹骰、分类失败/超时按 requires_check 保守处理。
#   关系类工具（gen__bond_event / gen__update_npc_state）不拦，只注入中性
#   提醒「关系变化是否需检定，由你判断」。
# COC_ATTR_GATE=0（缺省）= 完全回退旧行为（provider 仍在装配里，一次判断后
#   全部返回——三绿与 30 轮基线逐项等价；30 轮真机数据在 1 下测得）。
# 缺省关的理由：门禁会改变 AI 的工具调用后果
#   （被拒 → 弹骰 → 下一轮再入账），是否设成产品默认要看过 30 轮真机数据再定。
COC_ATTR_GATE = _env_flag("COC_ATTR_GATE", "0")

# COC_ATTR_GATE_SHADOW=1（缺省 0）= 属性门禁只报不拦（只在 COC_ATTR_GATE=1 时生效）：
#   门禁命中「本该拦」时不拦——工具照常执行、不落 pending、不弹骰；只把这次
#   本该发生的拦截记进 state.typed_data.attr_gate.shadow_blocked
#   （{round, tool, reason, kind, item, at}，保留最近 KEEP_LOG 条）并 trace
#   `attr_gate/shadow_block`。用于在不改行为的前提下测「拦了会拦掉什么」。
# COC_ATTR_GATE_SHADOW=0（缺省）= 逐字回退：零状态写入、零额外 trace，判定与
#   放行/拒绝结果同未引入本开关之前完全一致。
COC_ATTR_GATE_SHADOW = _env_flag("COC_ATTR_GATE_SHADOW", "0")

# ============================================================
# 二十、COC 严格提交模式——开关
# ------------------------------------------------------------
# COC_STRICT_COMMIT=1 = 引擎内部定稿、对账后再一次性提交客户端：
#   ① 生成阶段：模型输出全部收进本轮缓冲（draft_buffer），**不推 delta**；
#      只推 status（「正在整理…」）——客户端看到占位，看不到半成品；
#   ② 定稿前程序对账（三面）：
#      · 属性门禁：本轮 HP / SAN / 物品变动是否有 round_checks 里类型匹配的检定
#        （登记表单源 coc/attr_gate.py；严格模式下只登记不拦工具）；
#      · 文本-状态一致性：正文有伤害/损失词（受伤/划伤/中枪/掉血/晕/理智-…）
#        但对应状态没变 → 冲突；
#      · 格式/人称/越界：复用现有守卫（5.5/5.6/5.65 已跑）+ 定稿后复核记录；
#   ③ 冲突：draft 暂存进 state（随存档落盘 → 断线/刷新可恢复），本轮不提交正文，
#      只发 check_request；玩家掷骰后由程序按骰点结算属性（失败=按正文落地；
#      成功=一次最小改写「按结果修补」，修补不可用则状态跟正文），再一次性提交；
#   ④ 提交：一条 delta（全文）+ round_end；history/save 对正文只写一次；
#   ⑤ 本轮已有未结算检定（pending）→ 复用那颗骰，不重复弹。
# COC_STRICT_COMMIT=1（缺省）= 引擎内部定稿、对账后再
#   一次性提交客户端：生成期不推 delta；冲突暂存 + 弹骰；骰点后程序结算再提交。
# COC_STRICT_COMMIT=0 = 完全回退现有流式（零回归；四套已去硬钉，跟随产品缺省；显式 env=0 可回退）。
# 缺省切 1 的依据：
#   · 100 条冲突注入（HP/SAN/物品/语义各 25）检出 100/100；
#   · 正常 50 轮误报 0/50；
#   · 冲突路径总延迟 P50 3625ms / P95 4359ms（n=12，真实 API）；
#   · 30 轮自然跑：单条提交 37/37 段、重复保存 0、卡死 0、冲突 0；
#   · 四套三绿与基线逐项相同；生产 saves 129→129（零新增）。
# 四套旧回归已去硬钉，跟随产品缺省；
#   显式 env COC_STRICT_COMMIT=0 可回退旧流式；严格模式由
#   scripts/test_strict_commit.py（102 项）与真机 30/50 轮覆盖。
COC_STRICT_COMMIT = _env_flag("COC_STRICT_COMMIT", "1")

# ============================================================
# 二十·补、KP 只读化——开关
# ------------------------------------------------------------
# KP_READONLY=1 = 把「登记/入册」从 KP 手里拿走，KP 只叙事 + 只读查旧记录：
#   ① KP 提示：删 register_entity / acquire_item / register_content / note_temp
#      四件写工具的工具段，以及【提取协议】【硬性提取】整段（提示词运行时改写，
#      见 coc/assembly.py `kp_readonly_prompt`；文件本体 prompts/kp_general.txt 不动）；
#   ② KP 工具菜单：剔除 `KP_READONLY_HIDDEN_TOOLS` 四件（engine/game_loop.py 在
#      组装 tools 时过滤）；KP 若仍按旧习惯点名调用，工具循环拦截——不执行、
#      不写库，只回一条中性拒绝并 trace（写工具对 KP 不可见且不可用）；
#   ③ 只读工具：`gen__query_his(question, entity?)` 随结构化提取模块注册——
#      返回既有记录行与旧事原文（recall_contract 只读取数面；不写库、不调 LLM）；
#   ④ 程序侧：entity_scan / entity_intake / reference_resolver / change_recheck /
#      fact_commit 照旧从草稿抽取入册，不依赖 KP 写工具（本开关不碰它们）。
# KP_READONLY=0（缺省）= 旧行为逐项不变：提示词文件本体、
#   23 件工具面、注入面均与加本开关之前逐字相同。
# 口径边界（本次不做）：骰子/HP/物品栏/时间/地点/线索等既有工具不在本开关内——
#   本开关只点名四件登记/入册工具，其余属物理支柱/既有玩法。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
KP_READONLY = _env_flag("KP_READONLY", "0")

# KP 写工具退场（KP_READONLY=1）时对 KP 隐藏/禁用的写工具
# （只作用于 KP 生成轮的工具菜单、KP 工具循环与写工具时代的注入面；程序侧对账轮
# kp_reconcile 仍按既有白名单直调 gateway，不受本表影响——那是程序发起的对账，
# 不是 KP 自己调工具）。
KP_READONLY_HIDDEN_TOOLS = ("gen__register_entity", "gen__acquire_item",
                            "gen__register_content", "gen__note_temp")

def kp_write_tools_off() -> bool:
    """KP 写工具是否退场（「工具物理化」）。

    KP_READONLY=1 → True；缺省 0 → False（旧行为不变）。
    运行期读本模块全局（测试可 patch config.KP_READONLY），
    菜单、工具循环、注入面共用这一个出口，避免三处判断各自漂移。
    """
    return bool(KP_READONLY)

# ============================================================
# 二十一、实例注入口注册表——开关
# ------------------------------------------------------------
# COC_PROVIDER_REGISTRY=1（缺省）= Engine 只从 `assembly.providers`（ProviderRegistry）
#   取 dice_offer / attr_gate / strict_commit 三个机制 provider。COC 工厂
#   build_default_assembly 已把**同一实例**同时填进旧字段与注册表（identity
#   保证在装配侧），故 0/1 两态取到同一对象、行为等价。
# COC_PROVIDER_REGISTRY=0（回退口）= 旧字段路径：Engine 直读
#   assembly.dice_offer / attr_gate / strict_commit——与引入本开关之前逐字等价。
# 缺省切 1 的依据：
#   · 0/1 两态已逐项等价验收：单测 37/37，四套 ✔/✘ 条目序列逐行相同
#   · 工厂双填同一实例（identity 在装配侧保证），1 下取值对象不变；
#   · 切 1 后新架构成为唯一执行路径，=0 仍保留逐字回退。
# 1 下若 assembly 未填 providers（伴侣/探针自建装配）→ Engine 回退旧字段，不丢
#   机制（见 engine/game_loop._provider 头注）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
COC_PROVIDER_REGISTRY = _env_flag("COC_PROVIDER_REGISTRY", "1")

# ============================================================
# 二十二、Stage 调度注册表——开关
# ------------------------------------------------------------
# COC_STAGE_REGISTRY=1（缺省）= `_run_stage_hooks` 改从 StageRegistry（engine/round_stage.py）
#   取相位内执行序：Stage(id/phase/order/fn)，排序键 (order, 注册序)。
# COC_STAGE_REGISTRY=0（回退口）= 旧路径：直读 `_stage_hooks[phase]` 列表，同款
#   (order, 注册序) 排序——与引入本开关之前逐字等价。
# 两态共用同一批 hook 对象：__init__ 把既有 _stage_hooks 条目包装登记，
#   add_stage_hook 之后双写（registry 只是「索引」），故 0/1 的执行顺序、
#   yield 事件、hook_error trace 文本逐字相同（四套逐项对比 + 单测为证）。
# 缺省切 1 的依据：
#   · 0/1 两态已逐项等价验收：单测 52/52，四套 ✔/✘ 条目序列逐行相同
#   · 两态共用同一批 hook 对象与同一排序键，1 的顺序/事件/trace 与 0 逐字相同；
#   · 切 1 后 registry 成为唯一执行源，=0 仍保留逐字回退。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
COC_STAGE_REGISTRY = _env_flag("COC_STAGE_REGISTRY", "1")

# ============================================================
# 二十二·补、S1 载体 / 阶段管线入口——开关
# ------------------------------------------------------------
# COC_STAGE_PIPELINE=0（缺省）= `process_round` 唯一入口直接委托 S1 载体
#   `_process_round_s1`（把现行 1621 行实现整体冻结为回退口；行为与改前逐字一致）。
# COC_STAGE_PIPELINE=1 = 入口走 `_process_round_pipeline`。本步它只是**占位**：
#   直接委托 `_process_round_s1` 并 trace(stage_pipeline_not_implemented)，
#   故 1 与 0 的事件序列/存档逐字相同，仅多一条 trace（S7 前不实现真实 Stage 化）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
COC_STAGE_PIPELINE = _env_flag("COC_STAGE_PIPELINE", "0")

# ============================================================
# 二十三、状态写入 owner 审计——开关
# ------------------------------------------------------------
# STATE_OWNER_AUDIT=1 = 打开「谁写了哪个状态类型」的审计：StateStore.set_data
#   每次写入按当前 writer（模块钩子/模块工具 = 模块名；核心/coc/trunk = engine）
#   与 owner 表（核心类型 → engine；模块类型 → 声明该类型的模块，来源
#   base_module.writes）比对，把 (writer, type, owner, violation) 记进轮级缓冲；
#   轮末 game_loop 汇总成一条 trace(audit, state_owner)（含本轮写入数、跨 owner
#   写数与 top 项）。**只记录，不阻断**——写入值、异常、存档一律不变。
# STATE_OWNER_AUDIT=0（缺省）= 完全回退：不建缓冲、不写 trace、工具循环不设
#   writer；四套回归与 30 轮基线逐项等价（0 态为对照）。
# 缺省 0 的理由：本步是 P4 第一步（只量化跨模块直写，供第二步强制拦截选热点），
#   切 1 是测量态而非产品默认；且 trace 每轮多一条审计行，产品态不打开。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
STATE_OWNER_AUDIT = _env_flag("STATE_OWNER_AUDIT", "0")

# ------------------------------------------------------------
# STATE_OWNER_ENFORCE（P2 升级：统一 owner 判定硬检查；P3 默认开启）
# ------------------------------------------------------------
# STATE_OWNER_ENFORCE=1（缺省，P3 默认）= 启用写前硬校验：经统一 owner 判定
#   （engine/state_access.py::evaluate_write / enforce_write）——engine 根可写
#   任意类型；模块只能写 writes 声明的类型（共声明均合法；核心类型声明即许可）；
#   delete_entity/set_round/reset/restore 仅 engine。越权写前抛 OwnerViolation，
#   不落盘、不追加该次 owner 审计。
# STATE_OWNER_ENFORCE=0（显式急停）= 完全回退：不读表、不判、不抛 = 关态行为。
#   与 STATE_OWNER_AUDIT 正交：AUDIT=1 时仍只记录（四键缓冲），ENFORCE 才阻断。
# 缺省 1 的理由：P2 实测（ENFORCE=1）与 P3 兼容门（ENFORCE=1 下全量 132/132）
#   已通过，owner 硬隔离具备默认开启条件；显式 0 保留为急停开关（开关法）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
STATE_OWNER_ENFORCE = _env_flag("STATE_OWNER_ENFORCE", "1")

# ============================================================
# 二十四、回检实体指代扫描 + 程序登记——开关
# ------------------------------------------------------------
# ENTITY_SCAN_ENABLED=1 = 每轮叙事定稿后（S1 之后、strict commit 之前）调一次
#   后台判定（coc/entity_scan.py）：AI 只标出正文里的称呼 / 归类（person/place/
#   item/org）/ 指认别名；程序侧按「精确名 → 已知别名 → AI 指认别名 → 未匹配」
#   匹配，未匹配走 create_entity + identity 条目，命中别名走 alias 条目，
#   结果写 state.typed_data.entity_scan 报告 + trace(entity_scan, scan)。
# ENTITY_SCAN_ENABLED=0（显式回退）= 钩子一次判断后直接返回：零 LLM 调用、零状态
#   写入、零 trace——与加本钩子之前的轮事件序列/存档逐项相同（开关法：可禁用验证）。
#   possessions、后台登记与 deferred replay 不运行；受控 ENTITY_SCAN=1 已验收
#   登记/详情/deferred replay 生效，边界修复后无 K-731/痕/刻痕独立 item；
#   显式 0 保留逐字回退。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_SCAN_ENABLED = _env_flag("ENTITY_SCAN_ENABLED", "1")

# ============================================================
# 二十五、事件链压缩 v0——开关
# ------------------------------------------------------------
# EVENT_CHAIN_ENABLED=1 = 两段全开（coc/event_chain.py）：
#   ① 提取：每轮叙事定稿后（pre_persist，order 2.5，排在敏感词 1.0、实体扫描
#      2.0 之后）调一次回检判定：AI 从 ctx.round_text 摘 1–3 张事件卡
#      （who/action/target/place/time/because/because_evidence/before/after/
#      who_knows/quote/scene_id），程序只存不判真假，落
#      state.typed_data.event_chain（key=轮次号）；because 可概括，证据必须逐字原文；
#   ② 注入：EventChain 模块随装配注册进模块总线，每轮 on_player_input 把
#      round_no - round > 8 的旧事件卡（最多 5 条，priority=3）注入 state 层。
# EVENT_CHAIN_ENABLED=0（缺省）= 钩子一次判断后直接返回，EventChain 模块也
#   不注册：零 LLM 调用、零状态写入、零 trace、模块数不变——与加本功能之前
#   逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：本步是事件链
#   第一层，先按显式 env 开跑 5 轮验证卡片质量，再谈是否切产品默认；开启后每轮
#   多一次后台 LLM 调用（延迟 + 配额），属产品取舍不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
EVENT_CHAIN_ENABLED = _env_flag("EVENT_CHAIN_ENABLED", "0")

# ------------------------------------------------------------
# EVENT_CHAIN_NARRATIVE=1 = 事件链**注入渲染**改用连贯因果叙事（只改渲染，
#   不改取数/窗口/存储/提取）：窗口外旧事件卡（同 EVENT_CHAIN_ENABLED 的
#   >8 轮、≤5 条）由「每卡一行【事件链】R12 …；因为…（原文：…）；之后…」
#   改成一段 2–5 句的叙事段落（那晚/后来/再后来承接；有 because 才写因为；
#   只用 who/action/target/because/after/place；不补细节、无机制词）；
#   无窗口外旧事件 → 照旧零注入。
# EVENT_CHAIN_NARRATIVE=0（缺省）= 原样保留每卡一行的事件行注入（零行为变化）。
# 缺省 0 的理由（1 时用叙事渲染，0 保持原事件行）：
#   新渲染面先按显式 env 做 50 轮 A/B（因果题/矛盾/沉浸），读过读数再谈产品默认；
#   本开关只在 EVENT_CHAIN_ENABLED=1（模块已注册）时有意义，单独置 1 不改装配。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
EVENT_CHAIN_NARRATIVE = _env_flag("EVENT_CHAIN_NARRATIVE", "0")

# ============================================================
# 二十六、回忆契约——开关
# ------------------------------------------------------------
# RECALL_CONTRACT_ENABLED=1 = 玩家提问旧事时，RecallContract 模块随装配注册进
#   模块总线（coc/recall_contract.py）：每轮 on_player_input 判定「问句信号 +
#   （实体/别名/坐标命中 或 之前/上次）」，命中则只读取既有 entity_entry /
#   event_chain 记录，注入 state 层 priority=1（问题前）；有记录 → 表头+事实行
#   （≤5 行），无记录 → 固定一行 IC 文案「此事无记录。用角色口吻说“不记得/
#   没听你说过/想不起来”，不要编，不要解释机制」。
#   问句信号：`？`/`?`，或剥离成对引号后句首/句末是疑问词
#   （谁/哪/什么/记得/之前/上次/为什么/怎么/是不是/吗/呢）；陈述句里的「什么」
#   不触发（v0 真机 B 场景「见我来了也没多说什么」误触发的修法）。
#   零 LLM 调用、零状态写入；不生成叙事、不改生成提示词。
# RECALL_CONTRACT_ENABLED=0（显式回退）= 模块不注册，on_player_input 一次判断后
#   直接返回：零只读遍历、零注入、零 trace、模块数不变——与加本功能之前逐项相同
#   （开关法：可禁用验证）。
#   ① IC 探针 5/5 not_in_prompt；默认 RECALL_CONTRACT_ENABLED=0 为根因之一，
#      用户明确要求打开并验证 IC 记忆；
#   ② 只改默认值，不改实现/提示词；显式 env RECALL_CONTRACT_ENABLED=0 仍可逐字
#      回退（开关法：可禁用验证）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
RECALL_CONTRACT_ENABLED = _env_flag("RECALL_CONTRACT_ENABLED", "1")

# RECALL_HISTORY_ENABLED=1 = 回忆契约追加「旧事原文」检索：
#   从 narrative_log 取问题相关旧轮叙事片段（top3、每段≤180 字、
#   与条目/事件合计≤10 行），注入「【旧事原文】」块。只读日志，不写条目、不调 LLM。
# RECALL_HISTORY_ENABLED=0 = 回退到 v2 行为（只取条目/事件卡，不读叙事日志）。
#   仅在 RECALL_CONTRACT_ENABLED=1 时有意义；缺省 1 = 父开关打开时历史检索随之生效。
RECALL_HISTORY_ENABLED = _env_flag("RECALL_HISTORY_ENABLED", "1")

# RECALL_CONTEXT_FIRST=1 = 回忆契约的「上下文优先」前置判定：
#   从问题抽 2–6 字片段（复用 question_fragments），与最近
#   CONTEXT_WINDOW=8 轮 narrative_log 正文做字面比对——
#   · 实体名本身不计入片段证据（命中问题实体的规范名/别名不算覆盖证据）；
#   · 非实体片段里至少 1 个 ≥3 字，或 2 个互不重叠的片段；
#   · 且命中问题里已登记实体/别名（实体仍须在最近正文出现）；
#   才判「上下文已覆盖」，本轮不注入回忆约束（条目/事件卡/旧事原文都不注入），
#   交给模型按上下文自己答；不满足 → 走原逻辑（触发即取数注入）。
# RECALL_CONTEXT_FIRST=0（缺省）= 关闭该判定，回到 v3「触发即注入」行为（仍受
#   RECALL_CONTRACT_ENABLED / RECALL_HISTORY_ENABLED 管）。
#   只在 RECALL_CONTRACT_ENABLED=1 时有意义；零 LLM 调用、零写库、不改提示词。
# 缺省 0 的理由：v1 缺省 1 实测误跳过——只凭实体名在
#   最近窗口出现就判覆盖，BC20 11/20（Q83/Q87/Q90 真丢召回）、20 轮烟测
#   fallbacks 0→2 且场景错乱/事实漂移；收紧判据后先按显式 1 验证，
#   不拿召回/体验换注入量。回退只需显式 0，不靠删代码（开关法）。
RECALL_CONTEXT_FIRST = _env_flag("RECALL_CONTEXT_FIRST", "0")

# ------------------------------------------------------------
# QA_PREFIX_ENABLED=1（缺省）= 问答命中 recall_contract 时，把现有回忆记录块
#   从 state 层上移到 static 前缀层（priority=0）；block/触发/检索/判官都不改，
#   只改 on_player_input 的注入层选择，并在 trace 标注 layer。
# QA_PREFIX_ENABLED=0（显式回退）= 保持原 state 层 priority=INJECT_PRIORITY 注入。
#   依据：分工原则（注入层是程序的客观规则，AI 判断权不变）+ 开关法（显式 0
#   逐字回退）+ 有序度（static 仍走既有 _trim_layer 硬预算裁剪）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
QA_PREFIX_ENABLED = _env_flag("QA_PREFIX_ENABLED", "1")

# ------------------------------------------------------------
# RECALL_QUOTE_ENABLED=1（缺省）= 回忆契约渲染选中条目时，若条目 quote 非空且
#   未包含于 content，追加「（原文：<quote>）」（quote 与 content 同样过单行
#   clip；行上限 MAX_LINE_CHARS 120→520、static 8500→12000 保证 quote 不被裁）；
#   只改渲染，不改选条/触发/模型/判官/事实。
# RECALL_QUOTE_ENABLED=0（显式回退）= 只读 content，渲染与加本功能前逐字相同。
# 依据：分工原则（quote 是写入时落库的客观原文，程序原样摆出，怎么答仍由 AI
#   判断）+ 开关法（显式 0 逐字回退）+ 有序度（单行与 static 预算有上限）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
RECALL_QUOTE_ENABLED = _env_flag("RECALL_QUOTE_ENABLED", "1")

# ------------------------------------------------------------
# RECALL_SLOT_ENABLED=1（缺省）= 回忆条目排序加入「槽位匹配」一档：
#   问题与 active 条目（content+quote）各做字面槽位信号
#   （quantity / reported_speech / shape / color / location / width / size /
#    timing / result / texture），共同槽位数 slot_match 排在「实体命中」之后、
#   「问题 n-gram」之前；只影响排序，不改触发/上限/渲染/quote/事件卡/prompt/state。
# RECALL_SLOT_ENABLED=0（显式回退）= 逐字走旧排序（实体命中 → n-gram → 时间），
#   与加本开关前逐项相同（开关法：可禁用验证）。
# 依据：分工原则（字面槽位是问题与记录的客观词面事实，是否采信仍由 AI 判断）
#   + 开关法（显式 0 回退）+ 剃刀原理（只加排序一档与两个纯函数，不调 LLM、
#   不做语义理解/硬命中）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
RECALL_SLOT_ENABLED = _env_flag("RECALL_SLOT_ENABLED", "1")

# ============================================================
# 二十六·补、叙事日志——开关
# ------------------------------------------------------------
# NARRATIVE_LOG_ENABLED=1 = NarrativeLog 模块随装配注册进模块总线
#   （coc/narrative_log.py）：每轮 on_round_end 把助手正文（压缩空白后截断 800 字）
#   与正文里出现的已登记实体名追加进 state.typed_data.narrative_log（key=轮次号，
#   append-only：同轮首条为准）。只写不注入、不写条目、不调 LLM；供回忆契约做
#   「旧事原文」只读检索（RECALL_HISTORY_ENABLED=1 时）。
# NARRATIVE_LOG_ENABLED=0（缺省）= 模块不装配：零写入、零 trace、模块数不变，
#   与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：新状态类型先按显式 env 开跑验证写入量/检索效果，切产品默认
#   前需要真机数据；回退只需显式 0，不靠删代码。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
NARRATIVE_LOG_ENABLED = _env_flag("NARRATIVE_LOG_ENABLED", "0")

# ============================================================
# 二十七、回检 AI——开关
# ------------------------------------------------------------
# MEMORY_RECHECK_ENABLED=1 = S1 草稿生成后、上屏前（严格提交 pre_persist，
#   order 1.5），对**回忆契约命中轮**调一次独立 checker AI（coc/memory_recheck.py）：
#   输入玩家输入 / KP 草稿 / 本轮记忆块 / 相关条目 / 相关事件卡；
#   输出 JSON verdict=pass|conflict|retcon|unknown。
#   conflict/retcon → 带 repair 让 KP 重写一次 → 再判一次；
#   仍 conflict/retcon → 按句外科修正（MEMORY_RECHECK_SURGICAL，缺省 1；只删
#   checker 引的冲突句）；外科结果为空才换固定安全 IC 行兜底
#   （不写中间稿进 history/display）。
#   只改本轮最终正文；不写状态、不改事件链/槽位、不改生成提示词。
#   前置：RECALL_CONTRACT_ENABLED=1（无记忆块就没有「命中轮」）且
#   COC_STRICT_COMMIT=1（严格提交保证 pre_persist 在上屏前；流式直出时跳过）。
# MEMORY_RECHECK_ENABLED=0（缺省）= 钩子不注册：零 LLM 调用、零 trace、
#   装配与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由（先显式 1 验证）：每命中轮多 1–3 次 LLM 调用
#   （判 + 重写 + 再判），且 checker 的误杀率尚未跑真机；先按显式 1 跑 5 轮
#   看「冲突是否下降 / 合法新增是否被误杀」，再谈产品默认。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
MEMORY_RECHECK_ENABLED = _env_flag("MEMORY_RECHECK_ENABLED", "0")

# MEMORY_RECHECK_SURGICAL=1（缺省）= 回检失败改「外科修正」：不整段换成固定安全 IC 行，
#   只按句删除 checker 引用的冲突句（evidence ≥2 字），其余原样保留；删空才兜底
#   （保留原稿首句/末句，仍空才 SAFE_IC_FALLBACK）。trace `surgical` 记
#   removed 句数 / kept 字数。只改本轮正文，不新增 LLM 调用、不改判据/阈值。
# MEMORY_RECHECK_SURGICAL=0 = 两处兜底位回到改动前（固定安全 IC 行），供开关法回退。
#   缺省 1 的理由：20 轮真机里有一轮是动作轮
#   （沿东街走到海边灯塔下、敲门），重写失败后整段换成固定行 → 玩家动作被取消、
#   地点行不随动作更新；外科修正只删 checker 引的冲突句，动作句原样保留。
#   显式 0 仍可逐字回到旧行为（开关法：可禁用验证）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
MEMORY_RECHECK_SURGICAL = _env_flag("MEMORY_RECHECK_SURGICAL", "1")

# FACT_SHEET_LEGACY_HEADER=1 = 事实块回「旧头/旧行名」（清单口吻调整前）：
#   头两行「【事实清单·以本表为准】/ 本表所列物品即全部可用物品。」；
#   行标签 时间/地点/在场/物品（空物品显示「物品：无」）。
# FACT_SHEET_LEGACY_HEADER=0 = 新头（保留，显式 0 可开）：头两行「【此刻】/ 随身所列
#   即全部可用物品。」；行标签 时间/地点/身边/随身（空随身显示「随身：无」）。
#   缺省 1 的理由：A/B 旧头 3.972 / 新头 3.945，
#   B 连续性标记 3 / A 0；规则「B≥A 才留新头」未过 —— 稳定优先回旧头。新头不删：
#   显式 0 即当前新头（开关法：两条路逐字可验证）。
# 开关法：1 = 逐字回到改动前（缺省）；0 = 当前新头。
# 极性：_env_flag 统一出口（非法值按开启=旧头；A/B 均显式设置）。
FACT_SHEET_LEGACY_HEADER = _env_flag("FACT_SHEET_LEGACY_HEADER", "1")

# SCENE_SCOPED_ENTITIES=1（缺省）= 读时场景投影：present 只收当前场景家族内、
#   status 为 present/缺省的 npc（最新 location 条目优先，无 location 才回退
#   data.placement.scene_id；当前场景取 scene_graph，无图回退 clock.now.place）；
#   异场景/无坐标/status nearby·unknown → 不进 present（present/缺省的非当前实体
#   落 unknown；nearby/unknown 仍按旧 status 分组）；current 空 → present 空。
#   场景物品行本来就按当前场景取；缺省开启后在场行与场景物品行同为当前场景基准。
# SCENE_SCOPED_ENTITIES=0（显式回退）= 旧行为逐字：present_groups 的 present 组收全部
#   非 scene_only 的 npc（status 缺省=present），不读实体坐标/当前场景。
# 缺省 1 的理由： 审计——0 态在场行不按当前场景过滤，与场景物品行双基准。
#   只读既有字段，不新增状态面、不写迁移、不改写路径。
# 回退只需显式 0（开关法：可禁用验证）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
SCENE_SCOPED_ENTITIES = _env_flag("SCENE_SCOPED_ENTITIES", "1")

# ============================================================
# 二十八、事实写回 v0——开关
# ------------------------------------------------------------
# FACT_WRITEBACK_ENABLED=1 = 每轮叙事定稿后（pre_persist，order 2.2，排在实体
#   扫描 2.0 之后、事件链 2.5 之前）调一次后台记录员判定（coc/fact_writeback.py）：
#   AI 只按【已登记名单】摘**显式断言**（主体照抄名单名 / content 一句短句 /
#   quote 逐字原文），不抽猜测/否定/假设/传闻，每轮最多 3 条；
#   程序侧只做客观校验（主体 resolve_mention 命中已登记实体/别名、quote 必须
#   原文有据、kind 必须在 ENTRY_KINDS 内、字面触发词剔除），通过后走
#   entity_model.add_entry(..., round, story_time, source_type="assertion") 唯一
#   写入路径追加条目（下一轮 recall_contract / known_entities 直接可读）。
#   同实体同 kind 已有不同内容的 active 条目 → **不覆盖**（旧条目一字不动、
#   不自动 supersede），另写 candidate_conflict finding 落 state.typed_data.
#   fact_writeback 报告（供回检/审计读）；比较面 = 属性类 kind（identity/
#   relation/possession/location）——event 是「发生的事」不是属性值、
#   entity_scan 登记层名称条目不是事实值，两者都不参与不同值比较（v0 真机
#   5 轮读数驱动，见 coc/fact_writeback.py 常量注）；同内容 → 去重不重复写；
#   无实体命中 → 不写。不写叙事、不改生成提示词、不改事件链/槽位/实体卡。
# FACT_WRITEBACK_ENABLED=0（显式回退）= 钩子一次判断后直接返回：零 LLM 调用、零状态
#   写入、零 trace——与加本钩子之前的轮事件序列/存档逐项相同（开关法：可禁用验证）。
#   回退显式 0（开关法）。每轮多一次后台 LLM 调用（延迟 + 配额）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_WRITEBACK_ENABLED = _env_flag("FACT_WRITEBACK_ENABLED", "1")

# 一、Claim 单源——写回 objective 停用
# ------------------------------------------------------------
# FACT_WRITEBACK_OBJECTIVE=0 = 事实写回**不再抽取/写回 objective 事实**
#   （possession / location / relation）：这三类改由 claim 物化
#   （`coc/claim_to_entry.py` → `fact_commit.commit` → `entity_model.add_entry`）。
#   保留的写回面：identity / event（status 是 claim 属性，不落 entry；
#   本引擎 ENTRY_KINDS 无 status）。
# 口径：过滤发生在写回钩子拿到抽取结果之后、提交之前（不改抽取提示词），
#   被丢弃的行以 reason=objective_disabled
#   记进 fact_writeback 报告 dropped[]，可审计。
# FACT_WRITEBACK_OBJECTIVE=1（缺省）= 旧行为逐项不变（开关法：0 才停用）。
# 注意：本开关只停写回侧；claim 物化侧另有 `CLAIM_TO_ENTRY_ENABLED` 开关
#   （缺省 0）。Claim 单源需要同时：CLAIM_TO_ENTRY_ENABLED=1 ∧
#   FACT_WRITEBACK_OBJECTIVE=0 ∧ FACT_COMMIT_ENABLED=1 ∧
#   FACT_WRITEBACK_ENABLED=1（后者是提交调用点；见 coc/claim_to_entry.py）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_WRITEBACK_OBJECTIVE = _env_flag("FACT_WRITEBACK_OBJECTIVE", "1")

# ============================================================
# 二十八·补、事实写回·完整 quote 段落扩展——开关
# ------------------------------------------------------------
#   提案/写回前，对每条 quote 只做一件事：若 quote 非空、能在本轮原文
#   `round_text` 定位、且所在段落长于 quote，则扩展为**包含该 quote 的完整
#   段落**（段落按换行切分；只加原文，不改写、不跨段落；空 quote / 定位不到 /
#   段落不长于 quote → 保持原 quote）；随后才走 build_assert_proposals /
#   旧直写路径。只动 quote 字段；content / 检索 / static 前缀 / 模型 / 判官
#   一字不动。
#   （“劝过三拨了。），第二槽位“他们都说看一眼就回来”未入 entry；证据 quote
#   应在写入端保留原段落，不在渲染/判官侧补猜。
# FACT_QUOTE_EXPAND_ENABLED=0（显式回退）= 保持原逐字 quote，写回行为与加本
#   扩展前逐项相同（开关法：可禁用验证）。
# 依据：分工原则（程序只按换行取原文段落，不改写、不判语义）+ AI 判断权保留
#   （是否写仍由既有客观校验决定，不因扩展补造/改写）+ 开关法（显式 0 回退）.
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_QUOTE_EXPAND_ENABLED = _env_flag("FACT_QUOTE_EXPAND_ENABLED", "1")

# ============================================================
# ------------------------------------------------------------
# FACT_ATOMIC_ENABLED=1（缺省）= 事实写回抽取改用原子提示词
#   （coc/fact_writeback.py `EXTRACT_SYSTEM_ATOMIC`）：
#   一条事实只写一个原子命题；数量与原话、颜色与形状、位置与状态等复合事实
#   必须拆成多条；每条独立给出 content/quote；quote 逐字、不编造；每轮上限
#   6 条；EXTRACT_MAX_TOKENS 提到 1200。只改抽取提示与上限，不改校验/写面/
#   quote 扩展/检索/内容适配，不建 fact_link。
#   边界：这是提示词软调律（LLM 输出约束），不是程序硬约束；原子性仍由
#   LLM 输出 + 后续基准验证，不能把提示变更伪装成硬约束。
# FACT_ATOMIC_ENABLED=0（显式回退）= 使用旧 EXTRACT_SYSTEM、旧上限
#   MAX_FACTS=3，写回行为与加本开关前逐项相同（开关法：可禁用验证）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_ATOMIC_ENABLED = _env_flag("FACT_ATOMIC_ENABLED", "1")

# ============================================================
# 二十九、事实关系判定 v0——开关
# ------------------------------------------------------------
# FACT_COMPARE_ENABLED=1 = 每轮事实写回之后（pre_persist，order 2.3，排在事实
#   写回 2.2 之后、事件链 2.5 之前）对**本轮写回的新条目**做关系判定
#   （coc/fact_compare.py）：
#   ① 程序粗筛候选对：同 entity_id、同为属性类 kind（identity/relation/
#      possession/location）、旧条目 active、时间窗口重叠（有故事时间则同一天；
#      无故事时间则同轮/邻轮）；
#   ② 回检 AI 只输出一份 JSON：relation=same|update|conflict|unrelated +
#      predicate/evidence/confidence（**不写库**，拿不到 state、不改条目）；
#   ③ **只产 relation 提案**（`ctx.relation_proposals`，字段 relation/entity_id/
#      old_entry_id/new_entry_id/evidence/confidence）——本模块不自已折条目；
#      same/update 的折进、conflict 的候选记录、unrelated 的不动，由 `fact_commit`
#      （pre_persist 2.35，见下节）同轮执行 = 事实表仍单写入口；
#   ④ confidence < 0.6 → ambiguous，**不产提案**；JSON 坏/枚举外 → error，不产提案。
#   只读条目表 + 写自己的报告类型；不写叙事、不改生成提示词、不改事件链/槽位/
#   实体卡/工具面。
#   前置：FACT_COMMIT_ENABLED=1（提案必须由单写入口执行）+
#         FACT_WRITEBACK_ENABLED=1（没有写回就没有「本轮新条目」）。
# FACT_COMPARE_ENABLED=0（缺省）= 钩子一次判断后直接返回：零 LLM 调用、零状态
#   写入、零 trace——与加本钩子之前的轮事件序列/存档逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：关系判定是「记录 → 一致性」的第二层，
#   先按显式 env 开跑 5 轮看关系分布/误报是否下降，再谈产品默认；开启后每对候选
#   多一次后台 LLM 调用（延迟 + 配额），属产品取舍不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_COMPARE_ENABLED = _env_flag("FACT_COMPARE_ENABLED", "0")

# ============================================================
# 三十、位移守卫 v1「未解释位移」——开关
# ------------------------------------------------------------
# PLACEMENT_GUARD_ENABLED=1 = 每轮登记「玩家位移守卫」（coc/placement_guard.py）：
#   · on_player_input（轮初）记首个 pc 实体的 scene_id / parent_id / coord；
#   · pre_persist 钩子（order 2.1，实体扫描 2.0 之后）——**主判点**：生产里唯一
#     改玩家坐标的路径是 entity_scan（pre_persist），它在 on_round_end 之后跑；
#     不前移就永远判不到自然轮的位移（窗口错位）。钩子重读坐标；变了且**本轮该
#     玩家没有 move_event**（state.typed_data.movement，coc/movement 记账）→ 记一条
#     「未解释位移：…」finding 落 state.typed_data.placement_guard 报告 + trace；
#   · on_round_end（轮末）——兜底：判轮初 → 轮末这段；本轮已判过同一段
#     （按实例上的已判快照）→ 跳过，不双报（同轮重入/兜底重跑同款）；
#   · 本轮有 move_event → 放行（零写入、零 trace）——守卫看事件，不看输入词表；
#     主动/被动/强制/超自然/场景位移都经事件记账，不再按词表猜。
#   · finding-only：不回滚坐标、不改 scene.active、不改实体、不注入 KP 提示、
#     不碰事件链；只在**有 finding 的轮**写报告（无 finding 零写入/零 trace）。
# PLACEMENT_GUARD_ENABLED=0（缺省）= 模块不注册（build_coc_engine），钩子取不到
#   实例、三个入口即便被手工直调也一次判断直接返回：零读取、零写入、零 trace——
#   与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：这是 finding-only 观测面，先按显式
#   env 跑 50 clean + 50 passive 初测读误报/漏报，再谈产品默认；检测面取舍不由
#   实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
PLACEMENT_GUARD_ENABLED = _env_flag("PLACEMENT_GUARD_ENABLED", "0")

# ============================================================
# 三十一、F4/F6 修复——开关
# ------------------------------------------------------------
# 把两个 finding 从「只报」升级为「可修复」，默认关：检测判据、finding
# 文本、KP 提示一句不改；开关打开后只改**检测之后的处置**。
#
# UNSUPPORTED_ENTRY_REPAIR_ENABLED=1 = F4「无据条目」检出后自动隔离条目：
#   · 条目 valid_to = 当前轮、status = "unsupported"（不删除，审计可读）；
#   · 回忆 active 面按既有 valid_to 口径自然排除（active = valid_to<=0 且未取代）；
#   · finding 照旧报、提示灯照旧（不因修复而少报）；
#   · 只标本轮新增 source_type=assertion 的条目（判据不变；判定点在
#     pre_persist 2.25 = 事实写回同段，所以写回刚写进来的条目现在也在窗口里）。
#   0（缺省）= 只报不改：条目一字不改，与加本开关之前逐项相同。
# PLACEMENT_REPAIR_ENABLED=1 = 「未解释位移」检出后把玩家坐标恢复到轮初：
#   · 只恢复 scene_id / parent_id / coord 三字段（importance 保持当前值）；
#   · finding + trace 照旧落（finding 文本不变，不改叙事、不注入 KP 提示）；
#   · 仅在 placement_guard 检出**无 move_event** 的位移时动作（需
#     PLACEMENT_GUARD_ENABLED=1）；被动/强制/超自然位移有事件 → 不检出、不恢复
#     （位移事件记账为准）；
#   0（缺省）= 只报不改：坐标保持被改后的值，与加本开关之前逐项相同。
#
# 缺省 0 的理由：修复会改写状态（F4 条目失效 / 玩家
#   坐标回滚），属产品取舍；先按显式 env 跑 50 clean + 50 passive 初测读修复率/
#   误报，再由用户决定是否产品默认。开关法：关态检测与 finding 一字不变。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
UNSUPPORTED_ENTRY_REPAIR_ENABLED = _env_flag("UNSUPPORTED_ENTRY_REPAIR_ENABLED", "0")
PLACEMENT_REPAIR_ENABLED = _env_flag("PLACEMENT_REPAIR_ENABLED", "0")

# ============================================================
# 三十二、通用变更声明 v0——开关
# ------------------------------------------------------------
# DECLARE_CHANGE_ENABLED=1 = 注册「通用变更声明」模块（coc/fact_change.py）与
#   工具 gen__declare_change：AI 在叙事里**说定**「某主体的某条事实从旧值变成
#   新值」时调一次，带 subject / predicate / old_value / new_value /
#   evidence_quote / cause / time。
#   程序只做五道客观校验：
#     ① subject 已登记（resolve_mention 命中实体/别名）；
#     ② 该主体存在 active 条目，content 与 old_value 匹配（空白归一后相等）；
#     ③ evidence_quote 在本轮原文里（空白归一后逐字子串）；
#     ④ cause 非空；
#     ⑤ time 不倒退（不早于该主体上一次已登记的变更时间）。
#   **不验**：cause 是否合理、变化是否该发生。
#   通过 → 旧条目 valid_to=本轮 + superseded_by=新 entry_id（保留不删，审计
#   可读）；新条目 content=new_value + source_type=assertion + evidence_quote +
#   cause（沿用旧条目 kind），并记 fact_change 台账（old/new/cause/quote/time +
#   新旧 entry_id/轮次）。任一校验不过 / 参数不全 / 写入异常 → 拒绝，条目与台账
#   一字不写（工具返回错误 + 该主体当前有效记录，供 AI 照抄后重试）。
#   不改 KP 提示 / 事件链 / 槽位 / 实体卡；不新建实体；零后台 LLM 调用（只有
#   AI 主动调工具才动作）。
# DECLARE_CHANGE_ENABLED=0（缺省）= 工厂不注册本模块：工具不存在、fact_change
#   类型不注册、零写入、零 trace——与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：变更声明会改写「当前事实」（旧条目失效），
#   属产品取舍；先按显式 env 跑真机 20 轮看工具调用率/变更质量，再谈产品默认。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
DECLARE_CHANGE_ENABLED = _env_flag("DECLARE_CHANGE_ENABLED", "0")

# ============================================================
# 三十三、NPC 内层生成器 v0——开关
# ------------------------------------------------------------
# NPC_POOL_GENERATOR_ENABLED=1 = 新会话生成一次「NPC 内层池」（coc/
#   npc_pool_generator.py）：只读 world_foundation.module_config 的世界基调
#   （年代/地域/基调/氛围/世界设定），**不读**场景 / 实体 / 剧情 / 历史——
#   生成面与当前上下文隔离。
#   · 一次调 LLM 出 5 张内层卡（3 flat / 1 ordinary / 1 complex）；
#     每张含 inner{history,fears,habits,voice,contradiction}，secret 可空；
#   · 生成后过客观闸门：schema / 张数与分布 / 长度条数 / 不得含当前实体名、
#     场景名、role 词（职业身份头衔词表）；任一不过整批拒绝、池里一个字不写；
#   · 通过 → 经 coc/npc_pool.save_card 唯一写入路径存**每会话独立池文件**
#     （coc/npc_pool_store：<saves>/npc_pool/<session_id>/npc_pool.json；
#     不进 StateStore 快照，只追加）。
#   · 失败（LLM 异常/超时/坏 JSON/命中禁止表）→ 记 trace、**不阻塞开局**；
#     池空即空着，后续按需补。
#   · 不注入 KP 提示、不注册工具、不绑定实体、不做匹配。
# NPC_POOL_GENERATOR_ENABLED=0（缺省）= 工厂不注册本模块：on_new_session 不
#   存在、零 LLM 调用、零写入、零 trace——与加本功能之前逐项相同（开关法）。
# 缺省 0 的理由：生成会增一次开局 LLM 调用（延迟 +
#   配额），且生成质量需真机读数；先按显式 env 跑真机看「是否仍锚定当前场景」，
#   再谈产品默认。属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
#
# 异步补池：同一开关还控制**补池**。
#   开关开 + `entity_scan` 新 npc 绑定成功一张池卡 → `scan_and_apply` 只调
#   `schedule_replenish(state)`：同一事件循环 `asyncio.create_task` 起后台任务
#   （`npc_pool_generator.replenish_to_target`），**绑定路径不 await**。
#   池正文移到每会话独立文件后，补池任务完成
#   即写文件，**落档（SessionManager.save）不 flush 补池**（原有 pre_persist
#   3.0 收尾钩子已移除）——任务晚于存档完成也不会被下一轮 restore 丢掉。
#   任务体只读世界基调逐张生成、同 v0 客观校验、经 npc_pool.save_card 入池，
#   目标 unused 回到 5；绑卡后池可短暂 4，
#   下一次绑卡若池空 → 无卡、不阻塞。
#   · 消费：store 取 unused → 标 bound → 写 store；会话侧只写实体 pool_card_id。
#   · 同池最多 1 个补池任务（接线层进程内去重）；任务在跑时再绑卡只记 deduped，
#     由在跑任务继续补到 5；
#   · 失败只落 `last_replenish(state)` + trace(`replenish_error`)，不崩、不回滚
#     绑定；失败即停，下一次绑卡再试（不在后台空转重试）；
#   · 补池延迟落任务汇总（`latency_ms`），**不计入绑卡延迟**（`pool_bind_ms` 只
#     量绑定本身）；进程退出未完成任务不保证完成，`pending_replenish` 可读，
#     退出时仍 pending 会往 stderr 记一行。
#   关态（缺省 0）：接线层连 import 都不做、零任务、零 LLM、零写入、零 trace；
#   关掉本开关的旧档池照常绑定、只是发完不补（不报错）。
NPC_POOL_GENERATOR_ENABLED = _env_flag("NPC_POOL_GENERATOR_ENABLED", "0")

# ============================================================
# 三十四、变更声明接回检 v0——开关
# ------------------------------------------------------------
# CHANGE_RECHECK_ENABLED=1 = 每轮草稿定稿后（pre_persist，order
#   1.45：回检 AI 1.5 之前、实体扫描 2.0 之前），调一次独立 checker AI
#   （coc/change_recheck.py）：先产变更提案，记忆回检 1.5 读 `ctx.change_proposals`
#   放行已确认变更；
#   输入本轮 draft / 当前 active 条目（subject/kind/content）/ 当前故事时间；
#   输出 `{"changes":[{subject, predicate, old_value, new_value, evidence_quote,
#   cause, time}]}`（无变化 → `{"changes":[]}`）。
#   程序逐条走 `fact_change.apply_change` 五道客观校验（主体已登记 / old 命中
#   active 条目 / quote 在本轮原文 / cause 非空 / time 不倒退；time 缺省用当前
#   故事时间）→ 通过才关旧开新 + 记 `fact_change` 台账；任一条不过只 trace、
#   不阻断本轮、不改叙事。
#   防重复：应用成功的变更记 `ctx.change_applied = (entity_id, old_value,
#   new_value)`；fact_writeback（order 2.2）对同一主体同 new_value 不再重复写
#   assertion（其余行为不变）。
#   不改 KP 提示、不改事件链/槽位/实体卡、不新增工具。
# CHANGE_RECHECK_ENABLED=0（缺省）= 工厂不注册本钩子：零 LLM 调用、零状态写入、
#   零 trace——与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：变更声明会改写「当前事实」（旧条目
#   失效），且每轮多一次 checker LLM 调用（延迟 + 配额）；先按显式 env 跑 10 轮
#   真机看变更/拒绝/重复，再谈产品默认。属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
CHANGE_RECHECK_ENABLED = _env_flag("CHANGE_RECHECK_ENABLED", "0")

# ============================================================
# 三十五、事实单写入口 v0——开关
# ------------------------------------------------------------
# FACT_COMMIT_ENABLED=1 = 把「事实写回」与「变更声明」都改成**提案**，由
#   `coc/fact_commit.py` 的 `commit()` 作为事实表唯一写入口：
#   · `change_recheck`（pre_persist 1.45，先于记忆回检 1.5）只产
#     `ctx.change_proposals`，不写；
#   · `fact_writeback`（pre_persist 2.2）只产 `ctx.assert_proposals`，不写；
#   · 2.2 末尾调 `fact_commit.commit(state, assert_proposals,
#     change_proposals, round_no, draft, now)`：**先 change 后 assert**，
#     同一实体 + 同一 kind 本轮有 change 时，与该 change.new_value 语义重叠
#     （空白归一后双向子串）的 assert → 丢弃；与现有 active 条目同内容的
#     assert → 跳过；change 校验失败 → 拒绝不写；其余 assert 正常写。
#   · 报告 `{applied, dropped, rejected}` 逐条带原因，落 `ctx.fact_commit_report`
#     + trace `commit`（本模块不新增状态类型）。
#   · 语义同义并入单写：`fact_commit.apply_relations()` 是
#     same/update 折进与 conflict 候选记录的唯一执行面（pre_persist 2.35
#     `fact_commit_relations_hook`，读 2.3 的 `ctx.relation_proposals` 同轮应用）：
#     same → 新条目折进旧条目；update → 旧条目折进新条目；conflict → 记
#     candidate_conflict 候选不折叠；unrelated → 不动。`FACT_COMPARE_ENABLED=1`
#     前置本开关=1（否则判定无执行面、不动作）。
#   · F4（pre_persist 2.25）在 2.2 之后，读到的就是提交后的条目。
#   开态要求 `FACT_WRITEBACK_ENABLED=1`（提交调用点在写回 2.2 末尾）；
#   `CHANGE_RECHECK_ENABLED=1` 时才有 change 提案。
# FACT_COMMIT_ENABLED=0（显式回退）= 两个提案方照旧各写各的（change_recheck 直接
#   apply_change / fact_writeback 直接 apply_facts），`fact_commit` 不被调用；
#   零提案槽、零提交报告、零 trace——与加本功能之前逐项相同（开关法）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
FACT_COMMIT_ENABLED = _env_flag("FACT_COMMIT_ENABLED", "1")

# ============================================================
# 三十六、回检按草稿取实体 v1——开关
# ------------------------------------------------------------
# RECHECK_DRAFT_ENTITIES_ENABLED=1 = 把回检 AI（`coc/memory_recheck.py`，
#   MEMORY_RECHECK_ENABLED=1 时注册的 pre_persist 1.5 钩子）的**输入源**从
#   「回忆契约命中轮的记忆块」换成「本轮草稿里的实体」：
#   ① 第一遍 checker 只读本轮草稿 + 最近 6 轮 HIS（原文），输出
#      `{"entities":[...],"references":[{"text","resolved","confidence"}]}`；
#   ② 程序对每个 entities / resolved references 调 `entity_model.resolve_mention`
#      解析到已登记实体/别名，逐个取**全部 active 条目 + 相关事件**；
#      解析不了的实体/引用 → unknown（不猜、不取事实、不阻断）；
#   ③ 第二遍 checker **只拿这些事实 + 草稿**判 conflict/retcon/change；
#      材料不全 → unknown 放行。
#   conflict/retcon 仍走既有「带 repair 重写一次 → 再判 → 安全 IC 兜底」；
#   change/pass/unknown 放行。只改本轮最终正文，不写状态、不改生成提示词。
#   开态不再要求 RECALL_CONTRACT_ENABLED=1（本路径不读记忆块、不依赖记忆召回）；
#   仍要求 COC_STRICT_COMMIT=1（上屏前；流式直出时跳过）。
# RECHECK_DRAFT_ENTITIES_ENABLED=0（缺省）= 走回检 AI v0 旧路径：仍要求
#   MEMORY_RECHECK_ENABLED=1 且 RECALL_CONTRACT_ENABLED=1，只在回忆契约命中轮
#   读记忆块/相关条目/事件卡判 conflict/retcon；零新增调用、零新增 trace。
# 缺省 0 的理由：本路径每轮多一次「取实体」LLM 调用，
#   且草稿实体解析的真实命中率/误杀率尚未跑真机；先按显式 1 跑 10 轮看读数，
#   再谈产品默认。属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
RECHECK_DRAFT_ENTITIES_ENABLED = _env_flag(
    "RECHECK_DRAFT_ENTITIES_ENABLED", "0")

# ============================================================
# 三十七、候选实体全量归属 v0——开关
# ------------------------------------------------------------
# ENTITY_INTAKE_ENABLED=1 = 每轮叙事定稿后（pre_persist，order=1.4：敏感词
#   1.0 之后、回检 AI 1.5 之前）跑一次「候选实体全量归属」（coc/entity_intake.py）：
#   ① AI 抽候选（宁多不扣）：从【用户本轮话】+【KP 草稿】标出人/地/物/组织/
#      代词/拿不准的称呼，每条 `{text, span, source, type_hint}`（span 由程序
#      按原文定位）；单轮上限 60 条，超出截断并在报告记 truncated；
#   ② 程序匹配（只读已登记名字/别名，`entity_model.resolve_mention` 唯一口）：
#      精确名/别名命中唯一已登记实体 → `bound`；同名/同别名/最长子串命中
#      多个实体 → `ambiguous`；无命中 → 进 ③；
#   ③ 未匹配交 AI 分类：`new_entity`（像新的人/地/物/组织）/ `non_entity`
#      （声音、情绪、动作、抽象）/ `ambiguous`（拿不准），每条给理由；
#   ④ 归属：每个候选必得 `bound|new_entity|non_entity|ambiguous` 之一
#      （AI 分类不可用/缺项时程序落 `ambiguous` 兜底，不猜 new_entity）；
#      `new_entity` **只产 pending_entity 提案，不注册实体、不写条目**——
#      落册仍由既有 entity_scan / 结构化提取走，避免双写；
#   ⑤ 报告落 `state.typed_data.entity_intake`（last/rounds，保留 20 轮）：
#      逐候选归属 + counts + coverage（有归属/总候选）+ bound_entity_ids +
#      pending_entities；另 trace(extract / classify / intake)。
#   `bound_entity_ids` 供回检第一遍复用（减少重复抽取），此处只产出该字段，
#   不改回检路径；`pending_entities` 是提案，不是登记。
# ENTITY_INTAKE_ENABLED=0（缺省）= 钩子一次判断后直接返回：零 LLM 调用、
#   零状态写入、零 trace——与加本钩子之前的轮事件序列/存档逐项相同
#   （开关法：可禁用验证）。
# 缺省 0 的理由：先做「归属与覆盖率」、不写实体；
#   开启后每轮最多多两次后台 LLM 调用（抽取一次 + 未匹配分类一次），且 80 句/
#   10 轮的真机读数尚未出来；先按显式 env 开跑验证覆盖率与分类质量，再谈
#   产品默认。属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_INTAKE_ENABLED = _env_flag("ENTITY_INTAKE_ENABLED", "0")

# ============================================================
# 三十八、指代 resolver v0——开关
# ------------------------------------------------------------
# REFERENCE_RESOLVER_ENABLED=1 = entity_intake.run_intake 在候选归属完成后，
#   追加一次「指代 → 先行词」解析（coc/reference_resolver.py）：
#   ① 程序建候选（只读 state）：近 6 轮 HIS 里出现过的已登记实体名/别名
#      （history）、当前场景实体 + 当前草稿提及的已登记实体（scene）、
#      指代句内已出现的名词短语（简单规则 + 本轮候选提及，sentence）；
#      每条候选带 candidate_id/entity_id/名字/类型/最近轮次/来源；
#   ② AI 逐条指认：`{index, antecedent_id, confidence, evidence, method}`，
#      antecedent_id 可空；多个都说得通时用逗号并列，不猜；
#   ③ 程序判定（只做阈值/合法性校验，不替 AI 选先行词）：
#      唯一合法候选 ∧ confidence ≥ 0.7 → resolved；
#      多候选 / 低置信 / 指到候选集外 → ambiguous；
#      无候选 / AI 没给 antecedent_id → unresolved；
#   ④ 结果只进 entity_intake 自己的报告 `references[]`（含 status/
#      antecedent_id/confidence/evidence/method）；不注册实体、不写条目、
#      不接落册（shadow）。
# REFERENCE_RESOLVER_ENABLED=0（缺省）= entity_intake 报告不出现 references
#   字段：零 LLM 调用、零状态写入、零 trace——与加本模块之前逐项相同
#   （开关法：可禁用验证）。
# 缺省 0 的理由：只做字段与可验收解析，
#   解析质量/误解析率尚未跑 80 句真机；先按显式 env 开跑评估，再谈产品默认。
#   属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
REFERENCE_RESOLVER_ENABLED = _env_flag("REFERENCE_RESOLVER_ENABLED", "0")

# ============================================================
# 三十九、pending_entity 去重与生命周期 v0——开关
# ------------------------------------------------------------
# ENTITY_INTAKE_PENDING_ENABLED=1 = `entity_intake.run_intake` 在产出本轮
#   `pending_entities` 后，把提案并入独立状态类型 `entity_intake_pending`
#   （coc/pending_entity.py）：
#   ① 归一 `canonical_key`：去首尾空白/标点、去前置量词
#      （一盏/一个/一位/一张/一条/一只/一封/一座/一间/一家/一把/一支）；
#   ② 同类型 + 同归一 → 同一 pending（跨轮只更新 variants/refs/last_seen，
#      不新增；同轮「一盏马灯 / 马灯」也合并）；
#   ③ 同名不同类型 → 分开，双方标 `ambiguous_type` 并互相登记
#      `ambiguous_with`（不合并）；
#   ④ 语义变体（账房先生/姓陆/陆先生）v0 只标 `variant_of` 候选指针，
#      **不自动合并**（留人工/AI v1）；
#   ⑤ 生命周期 pending|matched|registered|rejected|expired：
#      新建 pending；实体名/别名命中且实体更早 → matched；实体此后落册 →
#      registered；人工/规则拒绝 → rejected；超过 N 轮未动 → expired；
#   ⑥ 只写 `entity_intake_pending`；**不写 entity_entry、不建实体、不注册**。
#   N = `ENTITY_INTAKE_PENDING_EXPIRE_ROUNDS`，缺省 20，可配；
#   expired 只标状态，不物理删除。
# ENTITY_INTAKE_PENDING_ENABLED=0（缺省）= run_intake 一次判断直接跳过：
#   零状态写入、零 trace、报告不追加 `pending_store` 字段——与加本功能之前
#   逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由（只做去重与生命周期、不接生产）：先按显式
#   env 跑通 10 轮真机与单测，再谈产品默认；属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_INTAKE_PENDING_ENABLED = _env_flag("ENTITY_INTAKE_PENDING_ENABLED", "0")
# 过期轮数 N（缺省 20；运行时由 coc/pending_entity.expire_rounds() 读取，
# 非法值回退 20）。
ENTITY_INTAKE_PENDING_EXPIRE_ROUNDS = 20

# ============================================================
# 四十、pending 语义变体合并 v1——开关
# ------------------------------------------------------------
# ENTITY_INTAKE_PENDING_VARIANT_ENABLED=1 = `entity_intake.run_intake` 在
#   `pending_entity.ingest` 之后，对 pending store 里**同类型 / 最近 N 轮 /
#   字面重叠或同场景**的候选对调一次 AI 判定（coc/pending_variant.py）：
#   ① 候选对：同 type、`round - last_seen_round ≤ N`、字面重叠（子串或最长
#   实测 RAG-only 62/80、ensemble（只判 pronoun/description/unknown）
#      10 对（字面优先、重叠长者先）；
#   ② AI 输出 `{relation: same|variant|distinct|unknown, confidence,
#      evidence, canonical}`；
#   ③ 程序只做阈值/合法性校验：same/variant ∧ confidence ≥ 0.8 ∧ canonical
#      能对到这对里的一条 → 合并到 canonical；distinct/unknown/低置信/
#      canonical 对不上 → **不并**；
#   ④ 合并只改 pending：被并行的 variants/refs/轮次/type_hints/歧义链并进
#      canonical 行，被并行从 rows 移除，其 pending_id 与判定理由留在
#      canonical 行 `merged_from[]`（审计留痕）；**不写 entity_entry、
#      不建实体、不注册、不接落册**。
# ENTITY_INTAKE_PENDING_VARIANT_ENABLED=0（缺省）= run_intake 一次判断跳过：
#   零 LLM 调用、零状态写入、零 trace、报告不追加 `pending_variant` 字段——
#   与加本模块之前逐项相同（开关法：可禁用验证）。
# 本功能要求 `ENTITY_INTAKE_PENDING_ENABLED=1`（没有 pending store 就没有
# 候选对）；两开关都关 = 完全静默。
# 缺省 0 的理由（只做高置信合并与回放验收）：语义判定的
#   误并率尚未跑多轮真机；先按显式 env 开跑评估，再谈产品默认。属产品取舍，
#   不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_INTAKE_PENDING_VARIANT_ENABLED = _env_flag(
    "ENTITY_INTAKE_PENDING_VARIANT_ENABLED", "0")
# 候选对的「最近 N 轮」（缺省 10；运行时由 coc/pending_variant.recent_rounds()
# 读取，非法值回退 10）。
ENTITY_INTAKE_PENDING_VARIANT_RECENT_ROUNDS = 10
# 每轮最多送判的候选对数（缺省 10；运行时由 coc/pending_variant.max_pairs()
# 读取，非法值回退 10）。
ENTITY_INTAKE_PENDING_VARIANT_MAX_PAIRS = 10


# ============================================================
# 四十二、地点行程序同步 v0（读 scene.active 兜底）
# ------------------------------------------------------------
# LOCATION_SYNC_ENABLED=1 = 每轮 pre_persist（order 2.2，实体扫描 2.0 /
#   位移守卫 2.1 之后）自动更新事实清单地点行，不再依赖 KP 每轮主动调
#   gen__note_location：
#   · 取首个 type=pc 实体 + 本轮最后一条 move_event（**含 echo**；真机路径通常
#     只在玩家被提及时产生 echo）；
#   · to.scene → 场景实体 core.name；
#   · **没有 move_event** → 且 scene.active 本轮刚切换（round=本轮）→ 读
#     scene.active.entity_id → 该场景实体 core.name（真机常见 place 指代只切
#     scene.active、玩家坐标没动；指针停在旧轮 = 无新数据，不拿旧指针覆盖
#     KP 刚写的精确地点）；
#   · clock.now.place 不包含该名 → 写场景名（截 TUNABLE.fact_sheet.
#     place_max_chars，缺省 16；与 gen__note_location 同帽）；已包含
#     （KP 已写更精确地点，如「七号仓库门口」）→ **不覆盖**；
#   · 无本轮事件且 scene.active 未本轮切换 / 无 pc / 时钟不可用 / 场景实体
#     读不到 → 静默跳过；
#   · 不写叙事、不调 LLM、不改 KP 提示词、不碰事件链/实体/坐标；scene.active
#     只读，不写。
# LOCATION_SYNC_ENABLED=0（缺省）= 模块不注册（build_coc_engine）+ 阶段钩子
#   一次判断直接返回：零读取、零写入、零 trace——与加本功能之前逐项相同
#   （开关法：可禁用验证）。
# 前置：move_event / scene.active 由 ENTITY_SCAN_ENABLED=1 的扫描路径记账；
#   entity_scan 关 = 没有新事件、场景指针不前进 = 本钩子通常静默（不另造移动）。
# 缺省 0 的理由：先按显式 env 跑 20 轮烟测读地点行更新/不覆盖
#   行为，再谈产品默认；属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
LOCATION_SYNC_ENABLED = _env_flag("LOCATION_SYNC_ENABLED", "0")


# ============================================================
# 四十三、Entity/Coref 单阶段只读观测——开关
# ------------------------------------------------------------
# ENTITY_COREF_ENABLED=1 = 每轮叙事定稿后（pre_persist，order 1.3：候选归属
#   1.4 / 回检 AI 1.5 / 实体扫描 2.0 之前）做**一次** LLM 调用
#   （coc/entity_coref.py）：输入【用户本轮话】+【KP 终稿】+ 当前实体索引
#   （name/alias/type/id），输出 mentions[]：
#   ① 每条 `{text, span, type, entity_id, alias_of, confidence, evidence,
#      antecedent_text, unresolved, ambiguous}`；
#   ② 程序校验：span 必须在原文定位（否则按 text 重定位，仍找不到 → 丢弃）；
#      entity_id 必须存在（否则降级 unresolved）；代词/描写式指称必须给
#      antecedent_text 或 entity_id（都没有 → unresolved）；多候选 → ambiguous，
#      不猜；
#   ③ 报告落 `state.typed_data.entity_coref`（last/rounds，保留 20 轮）：
#      mentions + counts + rates（span 定位率/AI span 率）+ flags + alias/
#      antecedent 汇总 + entity_texts（同一实体多称呼）+ bound_entity_ids；
#   ④ **只 shadow**：不注册实体、不写 entity_entry、不改坐标/正文、不接落册；
#      唯一写入面是本模块自己的报告类型。
# ENTITY_COREF_ENABLED=0（缺省）= 钩子一次判断直接返回：零 LLM 调用、零状态
#   写入、零 trace——与加本钩子之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：先只读验证精度（20 轮 span 定位/
#   别名/歧义/无先行词读数），跑完再谈是否替换现有 entity_scan/intake；属产品
#   取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_COREF_ENABLED = _env_flag("ENTITY_COREF_ENABLED", "0")


# ============================================================
# 四十四、EntityBrief 只读观测——开关
# ------------------------------------------------------------
# ENTITY_BRIEF_ENABLED=1 = 每轮叙事定稿后（pre_persist，order 2.6：事件链 2.5
#   之后）由程序侧为最多 3 个实体组装一段叙事概述（coc/entity_brief.py）：
#   ① 数据：active 条目（superseded / 失效条目不进）+ 当前坐标 + PC 持有物
#      （仅 type=pc）+ 最近事件卡 who/target 命中；
#   ② 输出：entity_id/name/type/summary（1–3 句）/current/relations/
#      last_seen/source_entries/built_round；叙事字段**不含条目 ID、quote、
#      JSON 字段**；
#   ③ 缓存 key=entity_id，落 `state.typed_data.entity_brief`；source_entries
#      变了才重建概述（current/last_seen 按本次只读坐标/事件卡重算）；
#   ④ 1 跳 `brief_for_context(state, seeds, max_entities=3)`：种子实体的
#      brief + 最近事件卡关联实体 brief，最多 3 个，只返回 brief 不返回条目；
#   ⑤ **只 shadow**：不接 KP 注入、不改 fact_sheet / entity_context /
#      event_chain，不写 entity / entity_entry / placement / 正文；唯一写入面
#      是本模块自己的 cache/report 类型。
# ENTITY_BRIEF_ENABLED=0（缺省）= 钩子一次判断直接返回：零读取、零状态写入、
#   零 trace——与加本钩子之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：先只读验证 brief 读数（无条目 ID/
#   quote、superseded 不进、缓存失效、每轮 ≤3），跑完再谈是否接 KP 注入；
#   属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_BRIEF_ENABLED = _env_flag("ENTITY_BRIEF_ENABLED", "0")


# ============================================================
# 四十五、EntityBrief LLM 增量维护
# ------------------------------------------------------------
# ENTITY_BRIEF_LLM=1（且 ENTITY_BRIEF_ENABLED=1）= 本轮的 brief 不再只由程序
#   拼句：对 **dirty 实体**（active 条目的 source_entries 与缓存不一致，或首见）
#   调一次 LLM，按「旧 brief + 本轮新增条目 + 被退役条目 + 当前 placement /
#   possessions + 最近事件卡」增量改写 summary/current/relations/last_seen：
#   ① 每实体每轮最多 1 次；全局 dirty ≤3/轮，超出按最近变化轮次排序顺延到后续轮；
#   ② 输出校验：JSON 对象；summary 非空；叙事字段无 entry_id/quote/JSON；
#      source_entries 必填且必须是当前 active 条目编号的子集；
#   ③ 版本留存：每次成功改写把旧 brief 追加进
#      `state.typed_data.entity_brief_versions`（每实体保留最近 20 条）；
#   ④ LLM 超时/异常/坏 JSON/校验不过 → **回退旧 brief**（不写空、不追加版本），
#      该实体下轮仍 dirty 可重试。
# ENTITY_BRIEF_LLM=0（缺省）= 完全走既有程序拼装（coc/entity_brief.py 原路径）：
#   零 LLM 调用、零版本写入，与加本开关之前逐项相同（开关法）。
# 缺省 0 的理由（先只读，不接注入）：
#   此处只验证增量维护链（dirty/改写/校验/版本/回退），不接 KP 注入，不修改
#   fact_sheet / 注入面；开关默认值属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_BRIEF_LLM = _env_flag("ENTITY_BRIEF_LLM", "0")


# ============================================================
# 四十六、EntityClaim 只读观测——开关
# ------------------------------------------------------------
# ENTITY_CLAIM_ENABLED=1 = 每轮叙事定稿后（pre_persist，order 2.1：实体扫描
#   2.0 之后——本轮新登记 place/item 先落实体表，claim 才解析得到；
#   LocationAuthority 2.15 之前）做**一次** LLM 调用
#   （coc/entity_claim.py）：输入【KP 终稿】+ 实体索引 + 本轮 coref 指认 +
#   当前 active 条目，输出 claims[]：
#   ① 每条 `{entity_id, entity_text, attribute, value, text, occurrence,
#      quote, cause_text, confidence}`；属性枚举 possession/location/relation/
#      status；
#   ② text + occurrence（第几次出现，1 起）由程序定位 span（不给字符下标），
#      定位不到丢弃（次数对不上退回首现记 relocated）；quote 必须原文逐字
#      子串，否则丢弃；
#   ③ entity_id 必须存在于「coref 本轮指认 ∪ 实体表」；不存在的 id 不抢救，
#      id 为空时按规范名/别名做字面精确解析（多候选不猜）；
#   ④ 分类 supported/new/conflict/unsupported **只报告、不修**：supported=
#      同实体同属性 active 条目与值字面一致；conflict=有 active 条目但值不同
#      （候选冲突）或本轮前一条 claim 值不同；new=该属性无 active 条目；
#      unsupported=实体落不到 coref/实体表（此处不建实体）；
#   ⑤ 报告落 `state.typed_data.entity_claim`（last/rounds，保留 20 轮）：
#      claims + dropped + counts + attributes + rates（span 定位率/quote 逐字率）
#      + flags + conflicts + coref 摘要；
#   ⑥ **只 shadow**：不写条目、不建实体、不改坐标/正文，唯一写入面是本模块
#      自己的报告类型；**只从 KP 终稿抽**（玩家输入不进提示词）。
# ENTITY_CLAIM_ENABLED=0（缺省）= 钩子一次判断直接返回：零 LLM 调用、零状态
#   写入、零 trace——与加本钩子之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由：先只读验证 claim 级读数（定位/
#   逐字/分类），跑完再谈是否接条目写入/冲突检测；属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_CLAIM_ENABLED = _env_flag("ENTITY_CLAIM_ENABLED", "0")


# ============================================================
# 四十七、OOC 最近三轮窗口——开关
# ------------------------------------------------------------
# 只作用于发给模型的 history（engine/context_assembler.assemble）：
#   最近 OOC_KEEP_ROUNDS 个 assistant 回合内的 `//` OOC 行原样保留；
#   更早的 assistant 消息里：行首（可含空白）为 `//` 的行、含
#   `//骰子给你` 的旧行删除；删后消息为空则丢弃该消息。
#   当前玩家输入（assemble 的 player_input 实参）永不裁；
#   不动 history 存储 / display / 存档 / 提示词。
# OOC_WINDOW_ENABLED=0 = 回旧行为（history 原样进 messages）。
# 依据（宪法）：
#   · 开关法——模块必须能通过禁用验证（=0 回旧行为，逐项相同）；
#   · 剃刀——OOC 是设计内窗口，只做窗口裁剪，不新增缓存/重写/生成机制。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
OOC_WINDOW_ENABLED = _env_flag("OOC_WINDOW_ENABLED", "1")
OOC_KEEP_ROUNDS = max(0, int(os.getenv("OOC_KEEP_ROUNDS", "3")))


# ============================================================
# 四十八、地点唯一真源 / 地点到达录入——开关
# ------------------------------------------------------------
# LOCATION_AUTHORITY_ENABLED=1 = 地点行只由「当前轮 entity_claim 里的 PC 到达」
#   产生：pre_persist order 2.15（EntityClaim 2.1 之后、地点行同步/事实写回
#   2.2 之前）读 `state.typed_data.entity_claim.last`，要求报告 round=本轮，
#   逐条 claim 校验：
#   · subject（entity_id/subject_id）∈ type=pc 实体；
#   · attribute=location；
#   · 到达证据：movement_type ∈ {arrive, enter, return}；没有该键时 quote 含
#     到达动词（走进/走到/到达/回到/来到/进入/站到/跨进/推门进/踏进/返回）；
#   · quote 无否定/未完成（没到/没进去/半路/被拦/退回/锁着/封了…）；
#   · exit / depart / transit（movement_type 明确，或 quote 只有离开/出门/
#     路上/经过而无到达证据）→ **不写**；纯提及/提问 → 不写；
#   · 目的地：value 经 entity_model.resolve_mention 命中 type=place → 直接写；
#     未登记且名字是地点性名词（非代词/部位/抽象/动作短语，长度 ≤
#     TUNABLE.fact_sheet.place_max_chars）→ 建 type=place（source=authority，
#     data.origin 存 quote/round/claim_id）后写，每轮最多 1 个新建，建失败
#     不写；
#   命中取**最后一条**到达 claim（同轮终态）→ 把地点规范名（截
#   TUNABLE.fact_sheet.place_max_chars，缺省 16）写入 clock.now.place；无合格
#   claim / 旧报告 / 无 clock / 坏档 → 不写（不兜底、不猜）。
#   只写 clock.now.place（不写 entry / 事件 / 物品 / 坐标）；scene.active 由
#   本模块**派生**同步；trace 记
#   `location_arrival` / `location_place_created`；不调 LLM、不解析叙事、不判
#   位移成败（成败由 AI 在 claim 侧表达：失败位移不产 location claim 或 claim
#   值仍是旧地点）。
#   · scene.active 派生：地点行写成功后经 entity_scan.set_scene_active
#     同步；entity_scan 在 AUTHORITY=1 时不再因 place 提及写 scene.active（只记
#     scene_hold），单字「上/进」不再切场景。AUTHORITY=0 时 entity_scan 的显式
#     切换门逐字回旧行为。
# LOCATION_AUTHORITY_ENABLED=1 时**同时停用旧来源**：
#   · `coc.location_sync.enabled()` 返回 False（move_event / 输入地名 /
#     scene.active 三条旧来源整体不执行——否则 2.2 的 move_event 会覆盖 2.15
#     的 claim 结果，地点不再唯一）；
#   · `engine/game_loop._setup_core_tools` 不注册 `gen__note_location`（KP 菜单
#     移除；运行中开关变化前已注册的 handler 也首行 no-op）；
#   · `entity_scan` 的 scene 写面：AUTHORITY=1 时 `_scene_after_place` 不再写
#     scene.active（只记 scene_hold）；scene.active 由本模块从地点行派生。
# LOCATION_AUTHORITY_ENABLED=0（显式回退）= 本模块不注册 + 钩子一次判断直接返回：
#   零读取、零写入、零 trace；location_sync / note_location 行为逐项不变（开关法：
#   可禁用验证）。
#   place 提及写 scene.active=place_27，而 clock / scene_graph 的 PC 位置为
#   place_21。AUTHORITY=1 时 location_authority 写地点行后派生 scene.active、
#   entity_scan 停写旧指针，地点真源成为唯一写面（分工原则 / 单写面 / 剃刀）；
#   显式 env=0 保留旧行为可回退（开关法）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
LOCATION_AUTHORITY_ENABLED = _env_flag("LOCATION_AUTHORITY_ENABLED", "1")


# ============================================================
# 四十九、Claim Gate——开关
# ------------------------------------------------------------
# 条目写入前先要 claim 支撑（只覆盖 objective kind：possession / location /
# relation / status；identity / alias / event 不进门禁）：
#   · claim 来源固定为当前轮 `state.typed_data.entity_claim.last`；
#   · 匹配式：entity_id 相同 ∧ attribute 对应 kind ∧
#     （value 相同 ∨ quote 含 entry.content ∨ cause_text 非空）；
#   · 无 claim 报告 / 旧轮报告 / 报告出错且无 claim → 不拦（避免误杀整轮）。
# 模式：
#   · CLAIM_GATE_ENABLED=0（缺省）→ 旧行为：零读取、零写入、零 trace；
#   · CLAIM_GATE_ENABLED=1 + CLAIM_GATE_SHADOW=1 → 只报告：无 claim 的写入
#     照常落库，把本该拦截的记录追加进 `claim_gate.would_block`；
#   · CLAIM_GATE_ENABLED=1 + CLAIM_GATE_ENFORCE=1 → 强制：无 claim 的
#     objective 写入拒绝（ValueError `claim_gate_blocked:`），记
#     `claim_gate.blocked` + trace；ENFORCE 优先于 SHADOW。
#   · Claim 单源：`CLAIM_TO_ENTRY_ENABLED=1` 且单源前置
#     满足时，本门**降级为只分析**（ENFORCE 被忽略，最多按 SHADOW 记
#     would_block）——claim 物化成为 objective 唯一来源，门不再作写拦截。
# 缺省全 0 的理由（先出报告，再切强制）：先跑 20 轮
#   would_block 读数，再谈是否切强制；属产品取舍，不由实现侧决定。
# 极性：config 缺省走 _env_flag 统一出口；entity_model 运行时读同一组 env
#   时对非法值按缺省（不把写入门放大成开启，见 _claim_gate_flag）。
CLAIM_GATE_ENABLED = _env_flag("CLAIM_GATE_ENABLED", "0")
CLAIM_GATE_SHADOW = _env_flag("CLAIM_GATE_SHADOW", "0")
CLAIM_GATE_ENFORCE = _env_flag("CLAIM_GATE_ENFORCE", "0")


# ============================================================
# 五十、EntityBrief 叙事角色卡注入——开关
# ------------------------------------------------------------
# ENTITY_BRIEF_INJECT=1 = 每轮 on_player_input（模块装配于 coc/assembly）读
#   `state.typed_data.entity_brief` **最近一轮**的 briefs，把 pc/npc 的 briefs
#   转成叙事角色卡注入 state 层（`coc/entity_brief_inject.py`）：
#   ① 只取 `type in (pc, npc)`，按报告内顺序最多 3 张；
#   ② 每张卡只用 name / summary / current / relations 四个叙事字段，拼成
#      「【实体卡（叙事用）】」下的一行：
#      老周：码头上的老渔夫，说话慢。现在在码头灯下。关系：认识玛莎。
#   ③ **不打印** entity_id / source_entries / quote / 程序字段；
#   ④ **不写 state**（模块 writes 为空集）：不改 brief 生成、不改提示词、不改
#      事实清单、不碰事件链/条目/坐标/正文；与 fact_sheet 并存、不替代；
#   ⑤ 无 brief / 无 pc・npc / 字段全被丢弃 → 不注入（零注入、零 trace）。
#   ⑥ **投影时序**：只收
#      `built_round == 本轮轮次 - 1` 的 brief（FRESH_LAG=1，常量在
#      `coc/entity_brief_inject.py` 集中）；过期/缺 built_round → 该张不注入，
#      并 trace `stale_projection`（部分过期时新鲜卡照常注入；每轮仍 ≤3）。
#      brief 生成侧缓存命中会保留旧 `built_round`（entity_brief 既有语义：
#      built_round = 概述最后构建轮），故该实体的卡在未重建轮按过期处理。
# ENTITY_BRIEF_INJECT=0（缺省）= 工厂不装配本模块 + 钩子一次判断直接返回：
#   零读取、零注入、零 trace、模块数不变——与加本模块之前逐项相同（开关法：
#   可禁用验证）。
# 缺省 0 的理由（默认关，先只读接入 / 零注入）：
#   先只读验证「每轮 ≤3 张、有性格/口吻/关系、无 ID/quote」，跑完 20 轮读数再谈
#   产品默认；属产品取舍，不由实现侧决定。
# 依赖口径：源数据由 `ENTITY_BRIEF_ENABLED=1` 每轮产出；只开本开关而关掉
#   brief 生成时，旧档里最后留下的 briefs 会因 built_round 早于「上一轮」被判
#   过期 → 不注入 + trace stale_projection（投影时序门，不再注入旧档）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ENTITY_BRIEF_INJECT = _env_flag("ENTITY_BRIEF_INJECT", "0")


# ============================================================
# 五十一、Claim 单源——开关
# ------------------------------------------------------------
# CLAIM_TO_ENTRY_ENABLED=1 = 每轮 claim 报告（pre_persist 2.1 `entity_claim`）
#   之后（pre_persist 2.12）由 `coc/claim_to_entry.py` 读
#   `state.typed_data.entity_claim.last`，只把 **objective + class=new** 的
#   claim（possession / location / relation）转成 `ctx.claim_assert_proposals`
#   （`type=assert`、带 `claim_id`）；2.2 事实写回钩子把该提案并入
#   `ctx.assert_proposals`，末尾调 `fact_commit.commit` 统一写库。
#   · 只物化：objective（status 不进 entry）、quote 逐字、subject/value 可解析、
#     非重复；supported/conflict/unsupported 只分析、不写；
#   · `claim_to_entry` **不直连 `entity_model.add_entry`**（全文件零 add_entry），
#     唯一写入路径仍是 `fact_commit` → `entity_model.add_entry`；
#   · 物化条目带 `claim_id`（entry 可选扩展字段，只在显式给出时写）；
#   · claim gate 在单源开启时降级为**只分析**：
#     enforce 被忽略，最多按 shadow 记 would_block，不再作为写拦截。
# 开态前置（缺一即 `enabled()` False，钩子一次判断直接返回）：
#   FACT_WRITEBACK_ENABLED=1（提交调用点）∧ FACT_COMMIT_ENABLED=1（唯一写入口）
#   ∧ FACT_WRITEBACK_OBJECTIVE=0（objective 抽取已停用，否则双写）。
# CLAIM_TO_ENTRY_ENABLED=0（缺省）= 钩子一次判断直接返回：零读取、零写入、
#   零 trace——与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由（默认关；先 20 轮）：先受控 20 轮验 claim_id/
#   拒绝路径/写入量级，再谈产品默认；属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
CLAIM_TO_ENTRY_ENABLED = _env_flag("CLAIM_TO_ENTRY_ENABLED", "0")


# ============================================================
# 五十二、Claim 单源开关矩阵启动断言
# ------------------------------------------------------------
# 背景：`CLAIM_TO_ENTRY_ENABLED=1` 而 `FACT_WRITEBACK_OBJECTIVE=1`（旧缺省）时，
#   claim 物化侧看到 objective 抽取仍开 → `claim_to_entry.enabled()` 返回 False，
#   但写回侧照旧抽 objective：结果是「单源开关开了却没单源」，既不拒绝也不告警；
#   反过来若 `FACT_WRITEBACK_ENABLED=0` / `FACT_COMMIT_ENABLED=0` 而单源开关=1，
#   则 objective 抽取已停 + 提案无人提交 = objective 静默断供。
# 判据（启动即判，不做每轮判断）：
#   · `CLAIM_TO_ENTRY_ENABLED=0` → 旧行为，零断言；
#   · `CLAIM_TO_ENTRY_ENABLED=1` → 必须
#       `FACT_WRITEBACK_OBJECTIVE=0`（不双写）∧
#       `FACT_WRITEBACK_ENABLED=1`（有提交调用点）∧
#       `FACT_COMMIT_ENABLED=1`（唯一写入口）。
#   任一不满足 → RuntimeError（进程拒绝启动），不静默带病跑。
# 极性：_env_flag 统一出口；断言只读开关，不改任何运行路径。
def validate_claim_switch_matrix(*, claim_to_entry=None, objective=None,
                                 writeback=None, commit=None,
                                 enforce_wiring: bool = True) -> None:
    """校验 Claim 单源四开关组合；错配直接抛 RuntimeError（启动拒绝）。

    参数仅供测试注入；缺省读模块级开关（与运行时同一份值）。
    `enforce_wiring=False` 只查 objective 双写（import 期用：20 轮脚本在
    `import config` 之后才把 FACT_WRITEBACK_ENABLED/FACT_COMMIT_ENABLED 置 1，
    import 期查它们会误杀）；`build_coc_engine` 入口用缺省 True 查全四开关。
    """
    cte = bool(CLAIM_TO_ENTRY_ENABLED if claim_to_entry is None
               else claim_to_entry)
    if not cte:
        return
    obj = bool(FACT_WRITEBACK_OBJECTIVE if objective is None else objective)
    wb = bool(FACT_WRITEBACK_ENABLED if writeback is None else writeback)
    cm = bool(FACT_COMMIT_ENABLED if commit is None else commit)
    problems = []
    if obj:
        problems.append("FACT_WRITEBACK_OBJECTIVE=1（objective 会被写回侧再抽一次，"
                        "与 claim 物化双写）")
    if enforce_wiring and not wb:
        problems.append("FACT_WRITEBACK_ENABLED=0（无提交调用点，claim 提案无人提交）")
    if enforce_wiring and not cm:
        problems.append("FACT_COMMIT_ENABLED=0（无唯一写入口，claim 提案无法落库）")
    if problems:
        raise RuntimeError(
            "CLAIM 单源开关错配：CLAIM_TO_ENTRY_ENABLED=1 要求 "
            "FACT_WRITEBACK_OBJECTIVE=0 ∧ FACT_WRITEBACK_ENABLED=1 ∧ "
            "FACT_COMMIT_ENABLED=1；当前 " + "；".join(problems) + "。"
            "启动拒绝（不静默双写/不静默断供）。")


# import 期即断言：真实启动（main/脚本）在 `import config` 时拒绝；
# 只查 objective 双写（wb/commit 可能由脚本在 import 后置 1——build_coc_engine
# 入口会用缺省 enforce_wiring=True 查全四开关）。
validate_claim_switch_matrix(enforce_wiring=False)


# ============================================================
# 五十三、冲突判定回流接线——开关
# ------------------------------------------------------------
# ADJUDICATION_ENABLED=1 = 每轮把 claim/candidate 冲突交给后台 AI 判定，结果经
#   `coc/adjudication.apply_result` 走既有条目写面（不新增写入路径）：
#   · 收集源（只读报告）：`fact_writeback` 本轮 candidate_conflict、
#     `fact_compare` relation 判定的 conflict（ctx 本轮报告）、`entity_claim`
#     本轮 claim conflict；同 (实体, 旧条目, kind, 新值) 去重；
#   · 每轮**最多 1 条** AdjudicationRequest（ADJUDICATION_MAX_PER_ROUND 硬上限
#     1；配 0 = 暂停收集），`asyncio.create_task` 后台 LLM 判定，**前台不 await**；
#   · 后台只产 decision=keep_old/keep_new/keep_both/supersede + supersedes_id +
#     reason + confidence；低置信（<0.6）或无原文证据 → keep_old + need_human；
#   · 结果在**下一轮** pre_inject（事实清单构建前）由 apply_result 落库，
#     所以下一轮才可见；本轮生成/存档不被判定阻塞；
#   · 失败（超时/坏 JSON/写面拒绝）只 trace + 落 `state.typed_data.adjudication`
#     自有报告，不阻断本轮；不写正文、不进 KP 上下文。
# ADJUDICATION_ENABLED=0（缺省）= 两个阶段钩子首行直接返回：零读取、零 LLM、
#   零写入、零 trace——与加本功能之前逐项相同（开关法：可禁用验证）。
# 缺省 0 的理由（默认关）：先受控 20 轮验证四类判定/去重/
#   下一轮可见/不阻塞，再谈产品默认；属产品取舍，不由实现侧决定。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
ADJUDICATION_ENABLED = _env_flag("ADJUDICATION_ENABLED", "0")
try:
    ADJUDICATION_MAX_PER_ROUND = int(
        os.getenv("ADJUDICATION_MAX_PER_ROUND", "1") or 1)
except (TypeError, ValueError):
    print("[config] 留痕：ADJUDICATION_MAX_PER_ROUND 非法，按 1 处理")
    ADJUDICATION_MAX_PER_ROUND = 1


# ============================================================
# 五十四、Portal 最小实现 / 场景图 B——开关
# ------------------------------------------------------------
# LOCATION_SCENE_GRAPH_ENABLED=1 = 地点行由「玩家请求 + KP 叙事判定」写：
#   pre_persist order 2.16（LocationAuthority 2.15 之后、地点行同步/事实写回
#   2.2 之前）读本轮 player_input（= 请求）与 round_text（= KP 终稿）：
#   · 请求：最后一次位移动词 + 其后的目的地短语（字面；不把动词当事实）；
#   · 否决：KP 出现路径否决（锁着 / 被拦 / 半路 / 断 / 退回 / 没能进去…）→
#     不写；**裸「挡住」不算**（「四面的墙把雾挡住了」仍可翻墙落进后院）；
#   · 到达证据：KP 出现目的地名/别名/门名，或玩家侧位移动词（NPC 的位移不算）
#     → 才写（请求写了茶馆、KP 仍在灯塔门边 → 无证据 → 不写）；
#   · 有通行构件证据（KP 本轮句内）且同场景/父子 → 建**单边** Portal
#     （from→to 只存一条，不建成对；重复同向幂等）；否则 fallback 只记
#     Transfer 事件（via=ad_hoc），**不建边**；
#   · 只写 clock.now.place；Type=place 目的地未登记且名字是地点性名词时建
#     type=place（source=scene_graph，origin 存 KP 引文/轮号），不新增类型；
#   · **程序不凭图自动转移**：无请求 / 被否决 / 无到达证据 → 图上有边也不动；
#   · 每轮 ≤1 Transfer；不调 LLM、不改提示词、不写 scene.active（既有
#     entity_scan 场景指针规则不变）。
# LOCATION_SCENE_GRAPH_ENABLED=1 时**同时停用 A 与旧来源**（单写面）：
#   · location_authority.enabled() 返回 False（A 2.15 钩子零动作）；
#   · location_sync.enabled() 返回 False（move_event / 输入地名 / scene.active
#     三条旧来源整体不执行，否则 2.2 的 move_event 会覆盖 2.16 的 B 判定）；
#   · engine/game_loop._setup_core_tools 不注册 gen__note_location（KP 菜单移除；
#     运行中已注册的 handler 首行 no-op）。
#   A/B 两开关同时为 1 时 **B 优先**。
# LOCATION_SCENE_GRAPH_ENABLED=0（显式回退）= 本模块不注册 + 钩子一次判断直接返回：
#   零读取、零写入、零 trace；A / location_sync / note_location 行为逐项不变
#   （开关法：可禁用验证）。
#   地点流水线已默认写地点；scene_graph 模块/类型必须同时注册，否则
#   scene_graph.apply_arrival_write 的图/Transfer 落库失败（transfer_persist_failed），
#   只剩 clock.now.place 更新。B=1 时地点仍走既有单写面 apply_arrival_write
#   （A/location_sync/note_location 让位，无第二写面）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
LOCATION_SCENE_GRAPH_ENABLED = _env_flag("LOCATION_SCENE_GRAPH_ENABLED", "1")


# ============================================================
# 五十五、地点语义检定器只读观测——开关
# ------------------------------------------------------------
# LOCATION_VERIFIER_SHADOW=1 = pre_persist order 2.17（场景图 B 2.16 之后、地点
#   行同步/事实写回 2.2 之前）读同轮 scene_graph.last 的移动候选：
#   · 候选：request.dest 非空 / filter.pc_movement / 把字句·被动 object_pc /
#     规则不确定（kp_veto / no_kp_arrival / unresolved / same_place）/
#     多目的地·假设字面特征；
#   · 每轮最多 1 次短 JSON LLM（temperature=0、max_tokens=96）：输入当前地点
#     （可能已错，仅参考）/ 已知 place 层级（parent/subplaces）/ 候选目的地
#     （已知地点+子地点+请求目标）/ 玩家请求/1–3 句 KP 原文，输出
#     is_pc_movement/parent_change/subplace_change/movement_type/destination
#     （允许 null）/result/evidence/confidence；
#   · 门控：is_pc_movement ∧（parent_change ∨ subplace_change）∧
#     movement_type∈{arrive,enter,return}（或 exit 且 destination 可解析）∧
#     result=success ∧ evidence 逐字 ∧ destination 可解析/可建 → 只记
#     would_write；子地点变化算移动；无目的地成功到达不写、记 suspect；
#     current 相同不再作为否决（current 只参考）；
#   · **只报告不写**：只写自有 typed_data location_verifier
#     （last/rounds，截尾 120），不写 clock/场景图/实体/条目，不建 place，
#     不改提示词/正文；60 轮统计触发/一致/分歧/误写/漏写/子地点/无目的地。
# LOCATION_VERIFIER_SHADOW=0（缺省）= 钩子首行返回：零读取、零 LLM、零写入、
#   零 trace（开关法：可禁用验证）；引擎行为与加本文件之前逐项相同。
# 缺省 0 的理由（默认关）：先用 60 轮回放验证「触发/轮、
#   一致/分歧、误写/漏写」，再谈是否接写入；接写入属下一节点的产品取舍。
# 依赖：候选/规则对照读 scene_graph.last；B 未开时只读 parse_request 退化，
#   报告 rule_available=False（仍不写）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
LOCATION_VERIFIER_SHADOW = _env_flag("LOCATION_VERIFIER_SHADOW", "0")


# ============================================================
# 五十六、地点 verifier 写入面——开关
# ------------------------------------------------------------
# LOCATION_VERIFIER_WRITE=1 = verifier 从只读转为**地点唯一写入面**（缺省臂）：
#   · 前置：LOCATION_SCENE_GRAPH_ENABLED=1（B 2.16 产候选；A/location_sync/
#     note_location 已被 B 让位，所以地点写入口只剩本臂）；
#   · scene_graph 2.16 **不写** clock / 不建 Place / 不写 Transfer / 不建 Portal /
#     不写 graph.placement，只把候选（target + 到达证据 + 通行构件）落 last；
#     KP vs 旧 clock 的冲突仍由既有 loc.suspect 机制只标不改；
#   · verifier 2.17 只在 would_write=true 时写：
#       - clock.now.place；
#       - 未登记目的地 → 建 Place（≤1/轮，带 KP quote）；
#       - Transfer（from/to/via/evidence）；
#       - Portal 只在「有通行构件证据 ∧ 同场景/父子」时建**单边**；
#       - scene.active 派生（复用 entity_scan.set_scene_active 单写面）；
#   · would_write=false → **保留旧 place**（不自动纠错、不自动回退、不建 place、
#     不写 Transfer/边）；规则候选与之冲突时只标 suspect（location_suspect）。
# LOCATION_VERIFIER_WRITE=0（显式回退）= 完全关：scene_graph 行为与加本开关
#   之前逐项相同；verifier 仍只观测（LOCATION_VERIFIER_SHADOW=1 时只报告，
#   SHADOW=0 时 2.17 钩子首行返回）。开关法：可禁用验证。
# 依赖：verifier 运行开关 = SHADOW ∨ WRITE（WRITE=1 时即使 SHADOW=0 也跑；
#   报告仍落自有 typed_data）。
#   后 scene_graph 2.16 规则臂仍在写，会把「手电」等物品名误写成地点，并让
#   verifier 2.17 后写被 round_idempotent 拒绝；启用本开关后 2.16 只产候选、
#   2.17 唯一写（既有 verifier_write_mode 分支），消除并行写面。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
LOCATION_VERIFIER_WRITE = _env_flag("LOCATION_VERIFIER_WRITE", "1")


# ============================================================
# 五十七、场景树本体 / 事件帧 gate——开关
# ------------------------------------------------------------
# PLACE_TREE_ENABLED=1 = Place 本体层生效（coc/place_tree.py）：
#   · Place 节点 schema：id/name/type/parent_id/aliases/evidence/created_round
#     + resident；type ∈ region/site/room/threshold/micro，缺省 room；
#   · micro/threshold 可建节点但 resident=False（不作为 PC 驻留 place），
#     必须挂已登记父节点；不允许无父；
#   · 别名归一：去修饰（海边/七号/观潮…）+ 门后缀（门口/门前/门边/门 同粒度）；
#     同 ID 合并（alias 并集/父级补空/evidence 首条），同名/同别名只复用不建
#     同义节点；
#   · 事件帧 gate（只应用，不抽帧/不调 LLM）：target.place_id 优先；无 id
#     按名/别名解析；解析不到 → unknown/no_write；五条件
#     pc_moved=yes ∧ actor=pc ∧ result=success ∧ target.type∈{place,threshold}
#     ∧ target!=current → 经 scene_graph.apply_arrival_write 写；同地 no-op；
#     每轮 ≤1 写；
#   · scene_graph.ensure_place 新建改走 place_tree.create_node（仍回调
#     create_place_entity 单核），并记录 type/parent/aliases/evidence。
# PLACE_TREE_ENABLED=0（显式回退）= 逐项回到加本模块之前：ensure_place 不写本体
#   行、不读本体层；apply_frame/check_gate 首行返回 disabled；零读取、零写入、
#   零 trace（开关法：可禁用验证）。
#   走 place_tree.create_node 唯一内核；显式 0 仍回退旧路径。
# 极性：_env_flag 统一出口（回退需显式 0）。
PLACE_TREE_ENABLED = _env_flag("PLACE_TREE_ENABLED", "1")


# ============================================================
# 五十九、树按包含重建 + 提示词收敛——两个开关，**缺省 0**
# ------------------------------------------------------------
# 步骤 1：PLACE_PARENT_CONTAINMENT_ONLY=1 = 新地点挂父**只按包含**：
#   · 只认程序可证包含的父：已登记子地点字面（「栈桥尽头」→ 栈桥）、
#     门口类基名（「门房门口」→ 门房）、KP 字面所有格（「七号仓库的门房」）；
#   · 删「默认挂当前节点/当前父」兜底：答不出是否必须先进入外层 → 不挂父
#     （顶级节点，顶级变多不算缺陷）；
#   · 只作用于**可驻留地点**（room/site/region）；门口/台阶等通道类名字仍
#     按 AI 的 owner 声明挂父（不能驻留 = 附属，见用户判据）；
#   · entity_scan 由 AI 给的 parent_text 同样过此闸（place→place 才判；
#     物品/人物/组织照旧 = 场景内成员，不是父子树）。
# PLACE_PARENT_CONTAINMENT_ONLY=0（缺省）= 现状：_infer_parent 末段
#   「SUBPLACE_HINTS 命中 → current 的父/current」照旧生效，entity_scan
#   的 parent_text 原样落库。
# 步骤 2：LOC_DERIVE_BOUNDARY=1 = 检定 LLM 只输出 5 字段
#   （is_pc_movement/destination/result/evidence/confidence），
#   from_scene/to_scene/passage/crossed_scene_boundary（+ movement_type）
#   由程序按树补：
#   · from_scene = 当前 clock 地点；
#   · to_scene = destination；若 destination 在树上与 from 同枝（自身/
#     祖先/后代）或相等 → to_scene = from_scene（同树 → 不换场景）；
#   · crossed_scene_boundary = destination 不是 from 的自身/祖先/后代；
#   · passage = 通道字面（door/stair/gap/path），没有 → none。
#   同时启用**最小提示词**（只有字段定义，无任何「门口算不算」规则句）。
# LOC_DERIVE_BOUNDARY=0（缺省）= 走旧 10 字段提示词与旧解析，逐项回到现状。
# 两开关联动校验：LOC_DERIVE_BOUNDARY=1 而生效提示词仍是旧 10 字段（或
#   0 而提示词是 5 字段最小版）→ 拒绝该臂启动并 warn（防止「新提示词 +
#   旧解析」错配；上一轮踩过：老提示词没有这四个字段）。
# 宪法依据：
#   · 分工原则：跨没跨 = 树上的结构事实（程序可判），不碰叙事「该不该到」；
#   · 开关法：两开关缺省 0 = 逐项现状；关态零新读取/零新写入；
#   · 有序度：判定失败按原路径，不抛不阻断；
#   · 剃刀：复用既有 _infer_parent/字面表/解析器，不新增结构。
PLACE_PARENT_CONTAINMENT_ONLY = _env_flag("PLACE_PARENT_CONTAINMENT_ONLY", "0")
LOC_DERIVE_BOUNDARY = _env_flag("LOC_DERIVE_BOUNDARY", "0")


# ============================================================
# 六十、第 6 字段 container——第三个开关，**缺省 0**
# ------------------------------------------------------------
# 步骤 3：LOC_CONTAINER_FIELD=1 = 检定 LLM 在 5 字段最小提示词上**多答一个
#   container**（6 字段：is_pc_movement / destination / container / result /
#   evidence / confidence）：
#   · container = 目的地若在某个已登记地点的内部（进去要先经过那个地点）时，
#     填那个外层地名；否则 null；
#   · 提示词**只加这一行字段定义**，不加任何「门口算不算/微地点算不算」规则句
#     （规则仍在程序里：跨没跨 = 树上的结构事实）。
#   生效条件：只在 LOC_DERIVE_BOUNDARY=1 的派生模式下允许；单独开（derive=0）
#   → check_switch_prompt_consistency 返回 False，startup_check 拒绝启动并 warn
#   （避免 6 字段提示词 + 旧解析错配）。
#   用处（两处，都只在各自开关同时为 1 时生效）：
#   1) 树挂父（PLACE_PARENT_CONTAINMENT_ONLY=1）：新节点顺序 = container →
#      字面证据（子名含父名 / X门口 / 通道 owner）→ 顶级；**禁止默认挂当前
#      节点**。container 必须能解析到已登记节点，解析不到按字面；
#   2) 同地/异地派生（LOC_DERIVE_BOUNDARY=1）：container 参与目的地路径拼接
#      （container/destination），再与当前节点路径比较。
# LOC_CONTAINER_FIELD=0（缺省）= 5 字段最小提示词与上一轮逐项相同：
#   零新读取、零新写入、零新 LLM 字段。
# 宪法依据：
#   · 分工原则：「这次移动发生在谁内部」是叙事事实（AI 管叙事应该），程序只判
#     「能否解析到已登记节点」这一客观是否，不替 AI 猜语义包含；
#   · AI 判断权保留：container 由 AI 答一次；程序不预判、不兜底、不默认挂当前；
#   · 开关法：三开关缺省 0，关态逐项现状；
#   · 有序度：解析失败退回字面路径，不抛不阻断本轮；
#   · 剃刀：只加一行字段 + 一个父级优先位，不新增结构。
LOC_CONTAINER_FIELD = _env_flag("LOC_CONTAINER_FIELD", "0")


# ============================================================
# 六十一、gate 改用 destination 做树路径比较——独立开关，**缺省 0**
# ------------------------------------------------------------
# LOC_GATE_BY_DEST=1 = location_verifier 2.17 的 gate「写不写」不再看
#   ``crossed_scene_boundary``（LLM 自报 / 派生帧都会把「目的地是祖先/后代」
#   折成同场景），改看：
#   · 把 ``pred.destination`` 解析到树上节点（复用 destination_gate 的解析器、
#     别名表、微地点词表）；
#   · 与当前节点比**路径**：完全相同 → 同地不写；不同（含父子/兄弟）→ 写；
#   · destination 解析不出（未登记且无法建 / 通道构件 / 坏名）→ 退回原逻辑，
#     并 trace ``gate_by_dest_unresolved``；
#   · ``is_pc_movement=false`` → 不写（与原语义一致）。
#   写入目标取 destination 解析到的节点（「转角处→海边灯塔（祖先）」若沿用
#   派生帧折回的 to_scene 会被写面按 same_place 拒写）。
#   ``crossed_scene_boundary`` 字段保留**只作记录**，不再参与写判。
# LOC_GATE_BY_DEST=0（缺省）= 现状：gate 判定分支与加本开关之前逐项相同，
#   ``_dest_path_gate`` 一次都不调用（零新读取）。
# 宪法依据：
#   · 分工原则：「这次移动是否换了地点」= 树上的结构事实（程序可判），不碰
#     叙事「该不该到」；写不写由 destination 路径决定，不靠 LLM 自报 crossed；
#   · AI 判断权保留：destination 仍由 AI 答一次；程序只做树路径比较，不猜语义；
#   · 开关法：缺省 0，关态逐项现状（单测 TC-11 逐项对比改前 gate 输出）；
#   · 有序度：解析失败退回原逻辑，不抛不阻断本轮；
#   · 剃刀：复用既有解析器/父链/别名表，只加一处判定与一个报告字段。
LOC_GATE_BY_DEST = _env_flag("LOC_GATE_BY_DEST", "0")


# ============================================================
# 六十二、意图驱动地点流水线 · 增量 1——一条总开关，**缺省 1**
#   移除 gen__note_location；显式置 0 可逐项回退旧路径）
# ------------------------------------------------------------
# LOC_INTENT_PIPELINE=1 = 地点写面改走「意图触发 → 整段叙事抽一条轨迹 →
#   无轨迹不写 → 裁断后注入」：
#   P1 意图：从**玩家输入**抽 kind=move/forced/speak/act/none（「往…走」算
#     move；被拖/被抬/被带走/跟着算 forced）。意图只做两件事：触发 P2、
#     给 P2 一个先验目的地（不作事实）。
#   P2 轨迹：有移动意图才调一次 LLM，喂**整段 KP 叙事**（不截断），允许
#     主语省略/被动句；每轮最多一条，输出
#     {from,to,arrived,container,quote}；quote 必须逐字命中该轮叙事，
#     命中不了 → 轨迹作废。
#   P3 无轨迹不写：没有 to 或 arrived=false → **零写入、零 Transfer**；
#     旧「用候选/目的地补写」在新流水下不执行（旧件不删，只在开关 0 时走）。
#   P4 注入：裁断（ContextAssembler 按 HISTORY_MAX_MESSAGES 裁最旧）→
#     need_place_inject=true；组装时注入「当前地点：<树路径>」；出现新
#     轨迹 → 更新值；新轨迹原文已进上下文 → 清 flag。未裁断轮**不注入**，
#     旧事实块「地点：」行在新流水下隐藏。
#   container 由 LLM 每轮答（复用第 6 字段语义）；树开关
#     PLACE_TREE_ENABLED=1 时按 container 挂父，答不出/解析不到 → 顶级。
# LOC_INTENT_PIPELINE=0（显式回退）= 逐项回到现状：意图/轨迹/注入状态机零调用；
#   location_verifier 旧路径（crossed_scene_boundary 自报 / kp_place 一致性 /
#   suspect 停注）一行不改语义；事实块「地点：」行照旧。
# 宪法依据：
#   · 分工原则：A→B 与树路径是结构事实（程序可判）；「这次算不算移动/到没到」
#     由 AI 从叙事答一次，程序只做 quote 逐字/字段校验，不猜语义；
#   · AI 判断权保留：container/arrived 由 AI 答一次；程序不预判、不兜底；
#   · 开关法：缺省 1；显式置 0 的关态零读取/零 LLM/零写入；
#   · 有序度：解析失败/LLM 异常 → 本轮不写，不抛不阻断；
#   · 剃刀：复用既有 verifier/写面/树/事实块，不新增第二套写面。
# 对照变量（不是产品开关）：LOC_INTENT_FULL_NARRATIVE=0 只用于 A/B 的
#   「旧截断」对照臂；缺省 1=整段（P2 正式形态）。
LOC_INTENT_PIPELINE = _env_flag("LOC_INTENT_PIPELINE", "1")


# ============================================================
# 六十三、微地点落档（接口补件）——独立开关，**缺省 0**
# ------------------------------------------------------------
# PLACE_SUBPLACE_BUILD=1 = 轨迹目的地被判为**附属位置**时，`place_tree.apply_write`
#   允许建节点（不再直接 unknown_target）：
#   · 判为附属 = 字面命中 门口/门前/门外/墙根/墙边/檐下/台阶/梯口/塔顶/塔底/
#     窗口/后门/前门，或既有名字校验判为位置短语（microplace / part_suffix /
#     locative_suffix，如「下一层转弯的平台上」「海边灯塔外」），或轨迹带
#     container（AI 答的外层）；
#   · 挂父顺序：container（能解析到已登记节点）→ 字面去尾基名（X已登记）→
#     当前节点（同上回退时 trace ``subplace_parent_fallback``）；
#   · 同名同父已登记 → 复用不新建（沿用「同名 Place 0」不变式）；
#   · 节点类型沿用既有规则（门口/门边/门前 → threshold，其余按帧类型），
#     不新增类型、不新增写面：仍只经 ``place_tree.create_node`` +
#     ``scene_graph.apply_arrival_write``（每轮 ≤1 写、≤1 建点）。
# PLACE_SUBPLACE_BUILD=0（缺省）= 逐项现状：apply_write 不读新分支，附属短语
#   仍按原样 unknown_target 拒写（零新读取/零新写入）。
# 宪法依据：
#   · 分工原则：附属于哪个外层 = AI 答的 container / 已登记基名的字面事实，
#     程序只做解析与建点，不猜叙事；
#   · AI 判断权保留：container 由 AI 答；字面判不出回退当前节点并留 trace，
#     不由程序替 AI 判「这算哪个场景」；
#   · 开关法：缺省 0，关态逐项现状（单测含关态等价断言）；
#   · 剃刀：只加一个建点分支，复用 create_node / 父解析 / 写面，不新增第二套；
#   · 有序度：解析不到/建不出 → 仍返回 unknown_target，不抛不阻断本轮。
PLACE_SUBPLACE_BUILD = _env_flag("PLACE_SUBPLACE_BUILD", "0")


# ============================================================
# 六十四、地点分割 · 按路径作用域——独立开关，**缺省 0**
# ------------------------------------------------------------
# PLACE_PATH_SCOPED=1 = 地点身份 = **(父节点, 名字)**，不是裸名字：
#   · 解析目的地：先按 (container, name) 精确找；找不到再按名字找——只有
#     「同名节点唯一」才复用；
#   · 同名多义（门口/门前/塔顶/小屋…泛称）：**不跨场景复用**；父链包含
#     当前节点者优先，否则在 container（或当前节点）下新建同名子节点；
#   · 别名解析：只在**同一父作用域内**生效；「请求名比已登记名更长」的近名
#     （塔顶小屋 → 裸 小屋）一律不认；「请求名更短」的唯一后缀（码头 →
#     雾港码头）仍复用；
#   · 展示：一律树路径（`海边灯塔 / 门口`），不显示裸名；同地判定按路径比，
#     不按裸名比（同名不同父 ≠ 同地）；
#   · 当前节点取 `graph.placement`（id）而不是 clock 裸名（同名多义时后者
#     解析不到唯一节点）。
# PLACE_PATH_SCOPED=0（缺省）= 逐项现状：解析/别名/展示/同地判定一行不改，
#   同名节点仍按裸名复用（跨场景共用）。
# 宪法依据：
#   · 分工原则：(父节点, 名字) 是**结构事实**（树上的位置），程序可判；
#     「这轮到了哪」仍由 AI 从叙事答一次，程序只做解析/建点；
#   · AI 判断权保留：container 由 AI 答；程序不猜「这算哪个场景」——答不出
#     才退回当前节点并按现状建点；
#   · 开关法：缺省 0，关态零新读取/零新写入（旧 1345 条单测逐项同）；
#   · 剃刀：只加作用域判定与一个展示投影，复用既有 create_node / 父解析 /
#     写面，不新增第二套写面、不新增 LLM 调用；
#   · 有序度：解析不到/建不出 → 仍按现状 unknown_target 拒写，不抛不阻断。
PLACE_PATH_SCOPED = _env_flag("PLACE_PATH_SCOPED", "0")


# ============================================================
# 六十五、新地点默认挂当前节点——独立开关，**缺省 0**
# ------------------------------------------------------------
# PLACE_PARENT_BY_CURRENT=1 = 新建节点的挂父顺序补上「当前节点」：
#   ① container（AI 答的外层，可解析到已登记节点）
#   ② 字面基名（X门口 / X门前 / X墙根… 且 X 已登记；沿用既有 _infer_parent）
#   ③ **当前节点**（本轮叙事开始时 PC 所在节点，取 graph.placement；trace
#      ``parent_by_current`` + 报告 ``parent_by_current=true``）
#   ④ 顶级（仅 ①②③ 全不可用：无当前节点 / 新节点深度 >4；trace
#      ``parent_by_current_miss``）
#   · 只对**新建节点**生效：created_round == 本轮的节点才可能重挂（含
#     entity_scan 本轮先建的节点）；旧轮已在顶级的节点不重挂，避免搬动结构；
#   · 补丁扩面（entity_scan 当轮新建、父空的节点挂当前）：
#     ``apply_write`` 入口先扫**本轮 entity_scan 新建、父空**的地点节点，
#     同样挂当前节点（trace ``parent_by_current`` + ``source=entity_scan``）；
#     显式判过父（container/字面）/非地点类型/旧轮节点一律不动——
#     真机「值班房」就是 entity_scan 当轮新建、不是写目标，故上一轮漏挂。
#   · 深度 ≤4：新节点深度 = 当前节点深度 +1；超限按顶级并留痕；
#   · 当前节点取 graph.placement（与地点真值同源），不取 clock 字符串。
# PLACE_PARENT_BY_CURRENT=0（缺省）= 逐项现状：本段一次都不判（零新读取/
#   零新写入），新节点仍按 container → 字面 → 顶级。
# 宪法依据：
#   · 分工原则：「PC 本轮在哪」是程序已知的**客观状态**（graph.placement），
#     新节点挂哪是结构事实，程序可判；叙事内容仍由 AI 答；
#   · AI 判断权保留：container 仍由 AI 先答（①）；程序只在 AI 没答且字面
#     判不出时才用当前节点兜底，不改 AI 判定的归属；
#   · 开关法：缺省 0，关态零新读取/零新写入（单测关态等价）；
#   · 剃刀：只改已有挂父分支的最后一档，复用 create_node /
#     _reparent_to_container / 写入原语，不新增第二套建点、不新增 LLM 调用；
#   · 有序度：深度超限/当前节点不可解析 → 退回顶级，不抛不阻断本轮。
PLACE_PARENT_BY_CURRENT = _env_flag("PLACE_PARENT_BY_CURRENT", "0")


# ============================================================
# 六十六、地点层收口四条 F1/F2/F4——三个独立开关，**缺省 0**；F3 只查不修，不新增开关
# ------------------------------------------------------------
# PLACE_PARENT_SCENE_ANCESTOR=1（F1）= 兜底父改成「最近的场景级祖先」：
#   新节点需要兜底父（无显式父、无 container、字面推不出）时，不直接挂当前
#   节点，而是沿当前节点的父链找**最近的场景级节点**（含自身）：
#   · 跳过微地点类——名字等于/以 门口/门前/栈桥/转角/平台/墙边/台阶/檐下/
#     梯口/塔顶/塔底 结尾，或节点标了 ``is_micro``，或类型是 threshold/micro；
#   · 找不到场景级祖先 → 顶级（并留 trace）；深度超限规则同 PLACE_PARENT_BY_CURRENT；
#   · 只改「兜底父」这一档：显式父 / container / 字面父一律优先，仍然最强；
#   · 修的是实测：「值班房」被挂成 七号仓库/仓库栈桥/值班房——栈桥是临时落点，
#     不是场景，值班房应在码头这一级。
# PLACE_PARENT_SCENE_ANCESTOR=0（缺省）= 逐项现状：兜底父仍是当前节点本身。
# 宪法依据：
#   · 分工原则：父级的「场景级/临时落点」之分是**结构事实**（节点类型/已登记
#     名字），程序可判；「本轮到了哪」仍由 AI 答；
#   · AI 判断权保留：container/字面父仍是 ①②，程序不替 AI 判外层归属，只在
#     兜底这一档把「当前节点」换成「最近场景级祖先」；
#   · 开关法：缺省 0，关态零新读取/零新写入（单测含关态对照）；
#   · 剃刀：只改已有兜底分支的一档，复用 create_node / _reparent_to_container /
#     写入原语，不新增第二套建点、不新增 LLM 调用；
#   · 有序度：全链都判不出场景级 / 深度超限 → 退回顶级，不抛不阻断本轮。
PLACE_PARENT_SCENE_ANCESTOR = _env_flag("PLACE_PARENT_SCENE_ANCESTOR", "0")


# PLACE_ALIAS_MERGE=1（F2）= 别名归一（同址同名族，只做保守三类）：
#   ① 同父 + 名字包含（同族后缀 门口/门前/门边/门/里/内/中/处/侧/旁，或修饰
#      前缀 海边/七号/观潮）→ 合并到**较短**的那个；
#   ② 同父 + 描述词后缀（…的铁皮房 / …的小屋 / …的屋子）→ 归到该父下
#      **唯一**同类节点（同末字 房/屋）；
#   ③ 别名显式命中（既有 ``scene_graph.same_place_alias`` 字面表）→ 归一；
#   · 其余只记 ``alias_candidate`` trace，**不自动合并**；
#   · 归一不改节点 canonical 名（新名记为别名，解析/展示仍走既有口径）；
#   · 修的是实测：「铁皮房」（描述）与「值班房」（登记名）是同处两名，建了两个节点。
# PLACE_ALIAS_MERGE=0（缺省）= 逐项现状：建点前不做同址同名族归一（零新读取）。
# 宪法依据：分工原则（同址同名族是字面事实，程序可判）/ AI 判断权保留（判不
#   唯一只记候选，不猜）/ 开关法（缺省 0）/ 剃刀（复用同一 alias 表与建点入口）/
#   有序度（判不出 → 照旧新建，不抛不阻断）。
PLACE_ALIAS_MERGE = _env_flag("PLACE_ALIAS_MERGE", "0")


# PLACE_PARENT_TYPE_GUARD=1（F4）= 写父边时校验父必须是 place 类型：
#   · place 的父被解析成非 place（item/npc/未知 id，如实测 门房→item_6、
#     缝→item_12、桌上→item_58）→ 沿实体坐标父链/场景重挂**最近的 place 祖先**；
#     找不到 → 顶级；trace ``parent_not_place``；
#   · 同时提供存量扫描（只报不改）：``place_tree.scan_dirty_parents``；
#   · 只校验 place 的父边；item/npc 挂 item/place 的坐标语义不动。
# PLACE_PARENT_TYPE_GUARD=0（缺省）= 逐项现状：不校验、不重挂、零新读取。
# 宪法依据：分工原则（父边类型是结构事实，程序强制）/ AI 判断权保留（不改 AI
#   答的 parent_text 归属，只做类型校验与最近 place 祖先回退）/ 开关法（缺省 0）/
#   剃刀（复用既有 entity 坐标链，不新建实体）/ 有序度（找不到祖先 → 顶级）。
PLACE_PARENT_TYPE_GUARD = _env_flag("PLACE_PARENT_TYPE_GUARD", "0")


# ============================================================
# 六十七、B2-x 实体证据链——独立开关，**缺省 0**
# ------------------------------------------------------------
# ENTITY_EVIDENCE_CHAIN=1 = 新建实体时给 identity 条目补两样客观证据：
#   ① quote —— 从**触发该实体的叙事句**里截**逐字**片段（≤20 字）写入条目
#      quote 字段（quote 是 entity_entry 已有字段）；本模块只在叙事原文里
#      `str.find(称呼)` 定位后按句读/窗口切片，切不出来就 quote=""，绝不
#      生成、补全、改写任何文字；
#   ② place_id —— 取建实体那一刻的**当前节点 id**（`scene_graph.graph.placement`，
#      与地点真值同源）写入条目 place_id；节点不可得 → 空串 + trace。
#   · 已有实体补证据时**只补空值**（只动 source=entity_scan 的 identity 条目；
#     只填空 quote / 空 place_id，不覆盖任何非空值；seed 等其它来源条目不碰）；
#   · 取不到逐字命中 → 该条 quote=""，报告 evidence_missing + trace
#     `entity_scan/evidence_missing`（不许编——真机逐字命中率必须 100%）；
#   · 只填证据字段，不改实体登记/坐标/槽位/别名/关系，不改报告判定。
# ENTITY_EVIDENCE_CHAIN=0（缺省）= 逐项现状：_write_identity 走原路径
#   （quote=""、不写 place_id、无 trace）；单测 BX-4 逐项对照。
# 宪法依据：
#   · 分工原则：称呼在叙事原文里的位置是**客观事实**（子串命中），程序可判；
#     「这个实体是什么/意味着什么」仍由 AI 决定，本开关不生成任何叙事；
#   · AI 判断权保留：只记 AI 已标出的称呼在本轮正文里的位置，不补造称呼、
#     不改 AI 的分类与别名指认；
#   · 开关法：缺省 0，关态零新读取/零新写入/零 trace（原 1372 条单测逐项同）；
#   · 剃刀：只补 identity 条目已有的 quote 字段 + 一个证据用 place_id 字段，
#     复用 entity_model.add_entry 唯一写入口（不新增 typed_data 类型 / entry kind）；
#   · 有序度：定位不到 / 节点不可得 → 置空 + trace，不抛不阻断本轮登记。
ENTITY_EVIDENCE_CHAIN = _env_flag("ENTITY_EVIDENCE_CHAIN", "0")


# ============================================================
# 六十八、工具两阶段（提案态 → 提交态）——P1 开关，缺省 0
# ------------------------------------------------------------
# TOOL_TWO_PHASE_ENABLED=1 = 生成期工具只产生提案（作用域内存账本），
#   最终文本冻结后由 S6 单一提交口整体校验/依赖拓扑/证据重解析/落库/回执；
#   只有显式声明 write_mode="proposal" 的工具走提案分派，生产工具均未迁移。
# TOOL_TWO_PHASE_ENABLED=0（缺省）= 逐字旧路径：不创建提案作用域、不提案分派、
#   不调用提交口；现有工具直写与全部回归不变。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
# 依据：开关法（缺省 0、删除调用点即退场）/ 分工原则（程序只校验客观结构，
#   不判叙事）/ AI 判断权保留（提案不预判、不接管）/ 有序度（依赖失败只拒绝
#   相关提案、不半写）/ 剃刀（复用 StateStore 公开写口与 snapshot/restore）。
TOOL_TWO_PHASE_ENABLED = _env_flag("TOOL_TWO_PHASE_ENABLED", "0")


# ============================================================
# 六十九、地点准入第一切片——开关
# ------------------------------------------------------------
# PLACE_ADMISSION_ENABLED=1（缺省）= entity_scan 新建 place 前先过 resident
#   类型准入（coc/entity_scan.py）：
#   · mention 的 place_type 取 region/site/room/threshold/micro；
#   · 仅 region/site/room 允许 create_entity("place")；
#   · micro/threshold/缺类型/未知类型不建 place（即使有 parent 也不建），
#     报告记 place_admission_skipped 行 + counts.place_admission_skipped，
#     不伪造实体；
#   · apply_mentions 的 place 新建（含 pending 转正）与
#     reconcile_pending_entities 的 pending place 新建共用同一准入。
# PLACE_ADMISSION_ENABLED=0（显式回退）= 旧路径：place 新建照旧直接创建
#   （无 place_type 的旧 LLM 输出/旧 pending 行也照旧），报告不新增准入字段。
# 宪法依据：分工原则（类型准入是程序可判的客观规则，语义分类仍由回检 AI 给）/
#   AI 判断权保留（程序只按 AI 填的 place_type 放行或跳过，不改写、不猜、
#   不补类型）/ 开关法（缺省 1；显式 0 逐项回退旧路径）/ 有序度（不可建只跳过
#   该条，不阻断本轮）/ 剃刀（复用既有 report/counts 与 create_entity 单写口，
#   不新增状态类型、不建 micro 节点、不改 place_tree）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
PLACE_ADMISSION_ENABLED = _env_flag("PLACE_ADMISSION_ENABLED", "1")


# ============================================================
# ------------------------------------------------------------
# QUERY_EVIDENCE_ENABLED=1（缺省）= 启用「询问轮证据包 + 引用门」：
#   ① 仅询问轮（问句信号来自 recall_contract.is_question；见 coc/query_evidence）：
#      在 prompt 组装前只读地从 entity_entry + narrative_log/history 取原文，
#      固定编号 E1..En 注入【询问证据】块（不覆盖既有 recall_contract 注入）；
#   ② 生成后、写入/上屏前调用 gate_answer：解析回答里的 [E#]，只保留至少含
#      一个有效 E# 的句子，剔除无引用/坏引用句、去掉引用标记；证据块与校验
#      信息不上屏；证据包为空时走固定无记录兜底，不放行无引用编造；
#   ③ 只读、不写状态、不调 LLM、不改 history/display 写面语义；正常叙事轮
#      不受影响。
# QUERY_EVIDENCE_ENABLED=0（显式回退）= 不 import query_evidence、不构建证据、
#   不注入、不做引用门：行为与加本功能之前逐项相同（开关法：可禁用验证）。
# 边界：引用门只做 E# 存在性校验，不做语义支持/蕴含判定；E# 存在 ≠ 语义已证明。
# 依据：分工原则（程序管客观是否，AI 管叙事应该）/ AI 判断权保留（程序只摆
#   已有原文并事后校验编号，不替 AI 选答案）/ 盲 AI 原则（KP 只见事实与输出
#   规范，不见检索/校验过程）/ 有序度（读失败与无证据不阻断本轮，条数与长度
#   有上限）/ 剃刀原理（不调 LLM、不做语义判定、不改存储与写面）/ 开关法。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
QUERY_EVIDENCE_ENABLED = _env_flag("QUERY_EVIDENCE_ENABLED", "1")


# ============================================================
# ------------------------------------------------------------
# INFO_STATE_ENABLED=1（缺省）= 启用信息状态（coc/information_state）：
#   ① 游戏循环在叙事定稿后调用 capture_from_narrative（纯规则，不调 LLM）：
#      只识别明确的声音/传闻，写独立扩展类型 information_state 的
#      provisional 记录（source=unknown、cause_bindings 显式 unknown），
#      不写其它状态类型；普通比喻/气味/无声音词叙事零写入；
#   ② query_evidence 的“那声音/传闻”指代优先解析 info_id，禁止 sound→NPC
#      兜底；玩家未揭示来源时证据只给 observation，不泄露后台 source/cause；
#      无强 info → clarify。
# INFO_STATE_ENABLED=0（显式回退）= 不调用 capture、不写 information_state；
#   query_evidence 回到开关前的旧指代解析（sound 仍按既有实体候选处理）：
#   开关法可禁用验证。
# 宪法依据：分工原则（结构/角色槽/来源未知/知识边界是程序客观规则，信息含义
#   与回答仍由 AI 判断）/ AI 判断权保留（不补写因果、不做语义推断）/
#   盲 AI 原则（玩家视图未揭示时只吐 observation）/ 有序度（坏档读空、单轮
#   捕获有上限、捕获异常不阻断本轮）/ 剃刀原理（纯规则、无 LLM、只写一张表）/
#   开关法（显式 0 逐字回退）。
# 极性：_env_flag 统一出口（非法值按开启处理；回退需显式 0）。
INFO_STATE_ENABLED = _env_flag("INFO_STATE_ENABLED", "1")
