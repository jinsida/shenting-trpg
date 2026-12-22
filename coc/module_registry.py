# -*- coding: utf-8 -*-
"""COC 模块注册清单。

形态：main.py 经本模块 import（全树单源；同对象判据 `main.MODULE_CLASSES is
coc.module_registry.MODULE_CLASSES`）。26 类全部自 coc/ 包内 import，
注册表本体落 coc/ = 成分件与注册序同居。

为什么是独立文件而不是 coc/__init__.py：__init__ 载 26 import 则任何
`import coc.X` 先执行 26 类加载 → base_module 消费链 import
engine.game_loop → game_loop L31 `from coc import default_services`
→ 循环 import 炸点。

与 MODULE_DEFAULTS 的关系（归属不同）：本表只管「注册谁、按什么
顺序」；开机开关 MODULE_DEFAULTS（26 键 dict）留 config.py L43-76（核心
py-modules，配置件——「运行时可通过 Web 面板切换」的初始值层）。注册循环
的消费动作（main.py lifespan：MODULE_CLASSES 逐类构造 + config.
MODULE_DEFAULTS 取开关）留在 main.py。
"""
from coc.check_trigger import CheckTrigger  # noqa: F401
from coc.entity_whitelist import EntityWhitelist  # noqa: F401
from coc.module_config_parser import ModuleConfigParser  # noqa: F401
from coc.structured_extraction import StructuredExtraction  # noqa: F401
from coc.time_flow import TimeFlow  # noqa: F401
from coc.theme_consistency import ThemeConsistency  # noqa: F401
from coc.clue_chain import ClueChain  # noqa: F401
from coc.chaos_seed import ChaosSeed  # noqa: F401
from coc.undercurrent import Undercurrent  # noqa: F401
from coc.major_event import MajorEvent  # noqa: F401
from coc.player_imprint import PlayerImprint  # noqa: F401
from coc.npc_behavior import NpcBehavior  # noqa: F401
from coc.player_state_awareness import PlayerStateAwareness  # noqa: F401
from coc.personality_mimicry import PersonalityMimicry  # noqa: F401
from coc.personality_mask import PersonalityMask  # noqa: F401
from coc.absurdity_check import AbsurdityCheck  # noqa: F401
from coc.social_rapport import SocialRapport  # noqa: F401
from coc.emotional_response import EmotionalResponse  # noqa: F401
from coc.threat_rhythm import ThreatRhythm  # noqa: F401
from coc.wild_reversal import WildReversal  # noqa: F401
from coc.persona_silhouette import PersonaSilhouette  # noqa: F401
from coc.tag_settling import TagSettling  # noqa: F401
from coc.world_foundation_slice import WorldFoundationSlice  # noqa: F401
from coc.world_update import WorldUpdate  # noqa: F401
from coc.consistency_check import ConsistencyCheck  # noqa: F401
from coc.contact_log import ContactLog  # noqa: F401  （接触记录：只记录不消费）

# 模块注册表（顺序=声明 execution_order 的升序；开关默认值来自 config.MODULE_DEFAULTS）
MODULE_CLASSES = (
    ModuleConfigParser, ThemeConsistency, WorldFoundationSlice, EntityWhitelist,
    PlayerStateAwareness, EmotionalResponse, CheckTrigger, TimeFlow,
    ClueChain, ChaosSeed, Undercurrent, AbsurdityCheck, StructuredExtraction,
    MajorEvent, PlayerImprint, NpcBehavior, PersonalityMimicry, PersonalityMask,
    SocialRapport, ThreatRhythm, WildReversal, PersonaSilhouette,
    WorldUpdate, TagSettling, ConsistencyCheck, ContactLog,
)
