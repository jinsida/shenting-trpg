# companion —— 只给入口，不含实现

本目录是 **COC-only 公开包** 的伴侣线占位层，**不包含伴侣真实实现**。
伴侣（陪伴聊天）是一条独立实现线，本包只发布接口契约，不发布代码。

## 本目录里有什么

| 文件 | 作用 |
|---|---|
| `__init__.py` | `COMPANION_AVAILABLE = False` |
| `display_filter.py` | `strip_sys_traces` / `strip_sys_traces_raw` 原样返回 |
| `webapp.py` | `build_companion_engine(*a, **k)` 抛 `RuntimeError` |
| `instances.py` | 模块级 `__getattr__` 抛 `RuntimeError`（import 可过） |
| `persona.py` | `persona_from_entry` / `build_persona` 抛 `RuntimeError` |
| `INTERFACE.md` | 伴侣实现的接口契约 |

## 本包的实况

- `main.py` **没有** import `companion`（模块级零伴侣引用；伴侣相关流程不在本包）；
- 本包**没有** `/api/i/companion/*` 路由；
- `config.INSTANCES` 只有 `{"default": {}}`，条目里**没有** `kind` 字段，启动期不会构造伴侣；
- 没有 `web_companion/`，`/companion/` 静态路由不挂载（404）。

`companion/` 只保证「独立实现按 `INTERFACE.md` 提供同名模块时，import 形态可用」；
stub 本身不参与本包启动，也不提供任何伴侣能力。

## 接入伴侣实现时

按 `INTERFACE.md` 提供同名模块/函数即可；装配与路由由接入方自己的入口负责，
本包 `main.py` 不需要改。
