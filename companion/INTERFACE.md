# 伴侣线接口契约（COC-only 公开包）

> 本包不含伴侣实现。`companion/` 下是契约 stub：import 形态可用，任何真正
> 构造或调用伴侣的入口都抛 `RuntimeError("companion implementation not included")`。
>
> **实况**：本包 `main.py` **不 import** `companion`，也没有 `/api/i/companion/*` 路由。
> 以下是 stub 暴露的契约面，供独立实现按同名模块对接；本包启动不消费这些入口。

## 0. 包级

```python
# companion/__init__.py
COMPANION_AVAILABLE: bool   # 本包恒 False
```

## 1. display_filter

```python
strip_sys_traces(text) -> str       # 显示面剥离系统痕迹；stub 原样返回
strip_sys_traces_raw(text) -> str   # 流式增量安全版；stub 原样返回
```

## 2. webapp（引擎装配入口）

```python
build_companion_engine(*args, **kwargs) -> Engine
# stub：直接抛 RuntimeError（不返回半成品引擎）

def __getattr__(name)   # stub：其余 Web 辅助函数访问即抛 RuntimeError
```

独立实现若要提供 `prep_input` / `open_day` / `close_day` / `read_state` 等辅助面，
由接入方自行定义，本包不调用。

## 3. instances（实例数据层）

```python
# companion/instances.py
def __getattr__(name)   # stub：import 可过，访问任何属性即抛 RuntimeError
```

独立实现若沿用本契约，可提供同名数据层（如 `validate_iid` / `get_instance` /
`instance_dir` / `create_instance` / `list_instances` / `rename_instance` /
`delete_instance` / `save_avatar` / `load_avatar` / `validate_avatar_bytes` /
`sessions_of` / `latest_session` / `discard_session` / `clear_sessions`，
以及 `InstanceError` / `InstanceLockedError`）；本包不访问这些属性。

## 4. persona（人设）

```python
persona_from_entry(*args, **kwargs) -> Persona   # stub：抛 RuntimeError
build_persona(*args, **kwargs) -> Persona        # stub：抛 RuntimeError
```

## 5. 本包路由面

- `/api/i/{instance_id}/...` 是 COC 引擎既有路由（角色 / 会话 / 聊天 / 检定 /
  模块 / KP），由 `main.py` 提供；
- 本包**没有** `/api/i/companion/*`，也没有 instances 增删改或 `/api/i/c/{iid}/*` 路由；
- `/companion/` 静态面不挂载（404）。
