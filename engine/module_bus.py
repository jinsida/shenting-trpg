"""
主干模块⑥：模块总线（不可拆卸、不可禁用）
==========================================
职责：
  - 模块总线 = 模块间通信唯一通道
  - 九项内建能力（最小实现）：
      1 模块注册与消息路由  2 模块开关  3 约束仲裁（优先级排序）
      4 消息过滤规则        5 故障降级 6 时序调度器（仅按 execution_order）
      7 多意图聚合器（只做格式统一+排序）  8 依赖管理（软依赖）
      9 执行轨迹记录（每轮轻量 trace）
  - 关键约束：总线只做"最小实现"，不解析复杂依赖图，不合并语义
  - 模块间不能直接调用、不能直接拼提示词，必须走总线消息协议
  - 统一错误类型与降级信号
  - 系统观测：作为总线扩展接口 get_health_report()，不独立成模块
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from .errors import ModuleUnavailableError
from .state_access import current_writer, register_module_writes, writer_scope  # owner 审计旁挂


class ModuleBus:
    """模块间通信唯一通道 + 全部模块的生命周期管理器。"""

    def __init__(self) -> None:
        self._modules: dict[str, object] = {}        # name -> module 实例
        self._enabled: dict[str, bool] = {}          # name -> 开关
        self._available: dict[str, bool] = {}        # name -> 故障降级标记（= 熔断位）
        self._fail_counts: dict[str, int] = {}       # name -> 故障次数（enable 时复位）
        self._filters: list[dict] = []               # 消息过滤规则
        self._trace: list[dict] = []                 # 本轮执行轨迹（每轮清空）
        self._pending_constraints: list[dict] = []   # 本轮收集到的约束（仲裁用，条目带 session_id）
        self.round_no: int = 0                       # 当前回合号（游戏循环维护）
        self.current_module: str | None = None       # 正在执行钩子的模块名
        # 约束池/请求池按 session 隔离。current_session_id 由 begin_round
        # 在 process_round 入口设置；同一实例上的轮事务由 web 侧实例级锁串行（main.py
        # InstanceRuntime），故用实例字段即可，不需要 contextvar。
        self.current_session_id: str | None = None
        self._structured_requests: dict[str, list] = {}  # 请求池：session 键 → 请求列表

    # ======================================================
    # 钩子统一执行（故障降级 + 轨迹）
    # ======================================================
    def run_hook(self, module_name: str, hook_name: str, *args, **kwargs) -> None:
        mod = self._modules.get(module_name)
        if mod is None or not self._enabled.get(module_name) or not self._available.get(module_name):
            return
        self.current_module = module_name
        # 钩子执行期间把 current_writer
        # 标成该模块，供 StateStore.set_data 记录"谁写的"。token 复位保证嵌套/异常都不泄漏；
        # 不开审计时该 contextvar 无人读 → 行为零变化（钩子协议/异常降级/current_module 不变）。
        _writer_token = current_writer.set(module_name)
        try:
            getattr(mod, hook_name)(*args, **kwargs)
        except Exception as e:
            self._mark_unavailable(module_name, e)
        finally:
            current_writer.reset(_writer_token)
            self.current_module = None

    async def run_hook_async(self, module_name: str, hook_name: str, *args, **kwargs) -> None:
        """钩子异步派发：模块有 <hook_name>_async 就 await 它，
        否则同步调用（保持旧语义）。

        准入/熔断判定、current_writer 标记与 current_module 复位、异常降级
        （_mark_unavailable）全部与 run_hook 逐项对齐——只是把"执行"这一步
        换成可等待，给 async 钩子（如需要 asyncio.to_thread 的实例）一个
        不阻塞事件循环的入口。未声明 async 版本的模块走同步回退，行为零变化；
        on_round_end / on_register / on_new_session / on_tool_result 等其余
        钩子的调用点不动。
        """
        mod = self._modules.get(module_name)
        if mod is None or not self._enabled.get(module_name) or not self._available.get(module_name):
            return
        self.current_module = module_name
        # 状态 owner 审计：与 run_hook 同点标 current_writer。asyncio.to_thread
        # 会复制 contextvars，线程内钩子读到的 writer 仍是本模块名。
        _writer_token = current_writer.set(module_name)
        try:
            _async_fn = getattr(mod, hook_name + "_async", None)
            if _async_fn is not None:
                await _async_fn(*args, **kwargs)
            else:
                getattr(mod, hook_name)(*args, **kwargs)
        except Exception as e:
            self._mark_unavailable(module_name, e)
        finally:
            current_writer.reset(_writer_token)
            self.current_module = None

    # ======================================================
    # 1. 模块注册与消息路由
    # ======================================================
    def register(self, module) -> None:
        """注册模块。总线做最小校验：声明了 reads/writes/execution_order 即可。"""
        name = module.name
        if name in self._modules:
            raise ValueError(f"模块 '{name}' 重复注册")
        for attr in ("name", "reads", "writes"):
            if not hasattr(module, attr):
                raise ValueError(f"模块 '{name}' 缺少必要声明: {attr}")
        self._modules[name] = module
        self._enabled[name] = bool(getattr(module, "default_enabled", True))
        self._available[name] = True
        self._fail_counts[name] = 0
        # 把模块声明的 writes 登记成
        # owner 表来源（core → engine / 模块类型 → 模块名）。只读登记，不校验、不改注册语义。
        register_module_writes(name, getattr(module, "writes", ()) or ())
        self.trace("bus", "register", f"模块 {name} 注册（order={getattr(module, 'execution_order', 0)}）")

    def route(self, msg: dict) -> None:
        """消息路由：msg = {from, to, type, payload}。to='*' 为广播。"""
        to, mtype = msg.get("to", "*"), msg.get("type", "generic")
        for f in self._filters:
            if not f["fn"](msg):
                self.trace("bus", "filter", f"消息 {msg.get('from')}→{to}:{mtype} 被过滤规则拦截")
                return
        targets = list(self._modules.keys()) if to == "*" else [to]
        for t in targets:
            mod = self._modules.get(t)
            if mod is None or not self._enabled.get(t):
                continue
            if not self._available.get(t):
                # 故障降级：向依赖者传递统一信号
                self.trace("bus", "degrade", f"目标模块 {t} 不可用，消息丢弃并通知依赖者")
                continue
            try:
                # writer 归属接收方：B 的 on_message 里写 state 不继承发送方 A 的 writer。
                with writer_scope(t):
                    mod.on_message(msg)
            except Exception as e:
                self._mark_unavailable(t, e)

    def register_filter(self, name: str, fn: Callable[[dict], bool]) -> None:
        """4. 消息过滤规则：fn(msg) 返回 False 则拦截。"""
        self._filters.append({"name": name, "fn": fn})

    # ======================================================
    # 2. 模块开关（开关法：任何模块必须能通过禁用验证是否真实生效）
    # ======================================================
    def enable_module(self, name: str) -> None:
        self._check(name)
        self._enabled[name] = True
        # 启用 = 同时复位该模块的熔断位/失败计数。
        # 只置 _enabled 而 _available 仍为 False 时，异常熔断过的模块
        # 「启用」后 run_hook/route 继续跳过（永久不可用），而 enable 是玩家
        # 唯一的恢复入口（main.py 模块开关路由）。disable/enable 的对外语义
        # 不变：仍是 enabled 开关 + on_enable/on_disable 回调 + trace 一条。
        self._reset_faults(name)
        mod = self._modules[name]
        if hasattr(mod, "on_enable"):
            self._safe_call(name, "on_enable", mod.on_enable)
        self.trace("bus", "enable", f"模块 {name} 已启用")

    def disable_module(self, name: str) -> None:
        self._check(name)
        self._enabled[name] = False
        mod = self._modules[name]
        if hasattr(mod, "on_disable"):
            self._safe_call(name, "on_disable", mod.on_disable)
        # 8. 依赖管理（软依赖）：通知依赖者自行处理
        for other_name, mod_other in self._modules.items():
            requires = getattr(mod_other, "requires", []) or []
            if name in requires and self._enabled.get(other_name):
                payload = {"disabled": name}
                try:
                    with writer_scope(other_name):
                        mod_other.on_message({"from": "bus", "to": other_name,
                                              "type": "dependency_disabled", "payload": payload})
                    self.trace("bus", "notify", f"已通知 {other_name}：其软依赖 {name} 被禁用")
                except Exception as e:
                    self._mark_unavailable(other_name, e)
        self.trace("bus", "disable", f"模块 {name} 已禁用")

    def is_enabled(self, name: str) -> bool:
        return bool(self._enabled.get(name))

    def enabled_modules(self) -> list:
        """6. 时序调度器（最小版）：仅按 execution_order 排序返回启用且可用的模块。"""
        mods = [m for n, m in self._modules.items()
                if self._enabled.get(n) and self._available.get(n)]
        return sorted(mods, key=lambda m: getattr(m, "execution_order", 0))

    def all_modules(self) -> list:
        return sorted(self._modules.values(), key=lambda m: getattr(m, "execution_order", 0))

    def get_module(self, name: str):
        return self._modules.get(name)

    # ======================================================
    # 3. 约束仲裁（优先级排序）+ 7. 多意图聚合器（格式统一 + 排序）
    # ======================================================
    @staticmethod
    def session_key(session_id) -> str:
        """session 键归一：None / 空串 → 同一「未绑定」键（""），其余原样字符串化。

        未绑定（""）＝注入发生在 session 未知期（如 new_game 的 on_new_session：真
        session id 尚未创建）。new_game 创建 session 后立即 adopt_unbound 归户，故
        正常运行期不产生未绑定条目；直调 API（测试/脚本）手工入池的条目仍按旧行为
        由下一轮消费，不因隔离而丢。
        """
        return "" if session_id is None else str(session_id)

    def begin_round(self, session_id) -> None:
        """轮始：设置「当前 session」（约束池会话隔离）。

        调用点：game_loop.process_round 入口（每轮一次；new_game 在 session 创建前
        另调一次 None，把钩子注入记为未绑定）。此后本轮的 add_constraint（模块
        inject_hidden_instruction / request_ai_output）都记在本 session 名下；
        arbitrate_constraints 只消费本 session 的条目。

        同 session 上一轮轮末入池的约束**保留**（「轮末入池、下轮消费」不变）；
        其他 session 的已绑定条目不动（留给属主 session 的下一轮，见 arbitrate）。
        session_id 传 None = 无会话上下文（不是"清空整池"）。
        """
        self.current_session_id = session_id

    def add_constraint(self, source: str, priority: int, kind: str, content: str,
                       session_id=None) -> None:
        """模块提交的叙事约束/隐藏指令先入池，组装前统一排序（不合并语义）。

        session_id 缺省 = 当前轮 session（begin_round 设置）。记录归属的目的只是让
        「轮末入池、下轮消费」只发生在同一 session 内（跨局串用修复）；优先级排序、
        内容、消费次数全部不变。
        """
        sid = self.current_session_id if session_id is None else session_id
        self._pending_constraints.append({
            "source": source, "priority": priority, "kind": kind, "content": content,
            "session_id": sid,
        })

    def adopt_unbound(self, session_id) -> None:
        """把「session 未知期」入池的约束归户到刚创建的 session（new_game 用）。

        on_new_session 钩子在 sessions.new_session 之前执行（module_ctx(..., "new", 0)），
        此刻真 session id 尚不存在 → 本局基调/氛围词/混沌种子一类注入只能先记未绑定；
        创建后立刻归户，保证首轮照旧消费、且不会落到别的局。
        """
        for c in self._pending_constraints:
            if self.session_key(c.get("session_id")) == "":
                c["session_id"] = session_id

    def arbitrate_constraints(self, session_id=None) -> list[dict]:
        """约束仲裁：只取本 session 的约束，按优先级升序（数值小者先=更硬约束）输出并
        从池中消费。

        - session_id 缺省 = 当前轮 session（begin_round 设置）；显式传参优先。
        - 未绑定（session 未知期入池）条目按旧行为由本次仲裁消费。
        - 其他 session 的**已绑定**条目本轮不注入、不移除（留给属主 session 的下一轮；
          跨局保留：A 轮末注入 → B 下一轮不含 → A 下一轮含），并 trace
          constraint_session_mismatch（残留被看见，但不再跨局消费）。
        """
        key = self.session_key(self.current_session_id if session_id is None else session_id)
        mine, rest, foreign = [], [], {}
        for c in self._pending_constraints:
            ck = self.session_key(c.get("session_id"))
            if ck == key or ck == "":
                mine.append(c)
            else:
                rest.append(c)
                foreign[ck] = foreign.get(ck, 0) + 1
        self._pending_constraints = rest
        if foreign:
            _detail = "、".join(f"{k}:{n}" for k, n in foreign.items())
            self.trace("bus", "constraint_session_mismatch",
                       f"当前 session={key or '∅'} 跳过其他 session 残留约束 {_detail} 条"
                       f"（不跨局注入，留给属主 session 的下一轮）")
        return sorted(mine, key=lambda c: c["priority"])

    # ---- request_ai_output 请求池：按 session 隔离 ----
    @property
    def pending_structured_requests(self) -> list:
        """请求池（按 session 隔离）：读写都只作用于当前 session，
        其他 session 的请求互不可见。轮首清空（game_loop 步 2）仍只清本 session。"""
        return self._structured_requests.setdefault(
            self.session_key(self.current_session_id), [])

    @pending_structured_requests.setter
    def pending_structured_requests(self, value) -> None:
        self._structured_requests[self.session_key(self.current_session_id)] = \
            list(value or [])

    # ======================================================
    # 5. 故障降级
    # ======================================================
    def _mark_unavailable(self, name: str, err: Exception) -> None:
        self._fail_counts[name] = self._fail_counts.get(name, 0) + 1
        self._available[name] = False
        self.trace("bus", "fault", f"模块 {name} 异常被标记为不可用：{type(err).__name__}: {err}")
        # 统一降级信号：广播 ModuleUnavailableError 语义（依赖者自行处理）
        for other_name, mod_other in self._modules.items():
            if name in (getattr(mod_other, "requires", []) or []):
                try:
                    with writer_scope(other_name):
                        mod_other.on_message({
                            "from": "bus", "to": other_name, "type": "dependency_unavailable",
                            "payload": {"module": name, "error": str(err)},
                        })
                except Exception as e2:
                    # 留痕：依赖故障通知二次异常不再静默吞掉（对齐同函数外层留痕）
                    self.trace("bus", "fault", f"依赖故障通知二次异常 "
                                               f"{name}→{other_name}：{type(e2).__name__}: {e2}")

    def _safe_call(self, name: str, hook: str, fn, *args, **kwargs):
        try:
            # on_enable / on_disable 等生命周期回调的写入归属该模块本身。
            with writer_scope(name):
                return fn(*args, **kwargs)
        except Exception as e:
            self._mark_unavailable(name, e)
            return None

    def _reset_faults(self, name: str) -> int:
        """复位熔断位/失败计数。返回复位前的失败次数（留痕/观测用）。"""
        fails = int(self._fail_counts.get(name, 0))
        self._available[name] = True
        self._fail_counts[name] = 0
        return fails

    def _check(self, name: str) -> None:
        if name not in self._modules:
            raise ModuleUnavailableError(f"模块 '{name}' 未注册")

    # ======================================================
    # 9. 执行轨迹记录（格式标准前期定义）
    # ======================================================
    def trace(self, module: str, event: str, detail: str = "") -> None:
        self._trace.append({"ts": time.time(), "module": module, "event": event, "detail": detail})


    def take_trace(self) -> list[dict]:
        t, self._trace = self._trace, []
        return t

    def current_trace(self) -> list[dict]:
        return list(self._trace)

    # ======================================================
    # 系统观测扩展接口（不独立成模块）
    # ======================================================
    def get_health_report(self) -> dict:
        return {
            name: {
                "enabled": self._enabled.get(name, False),
                "available": self._available.get(name, False),
                "fail_count": self._fail_counts.get(name, 0),
                "execution_order": getattr(m, "execution_order", 0),
                "reads": sorted(getattr(m, "reads", set())),
                "writes": sorted(getattr(m, "writes", set())),
                "requires": list(getattr(m, "requires", [])),
            }
            for name, m in self._modules.items()
        }

    # ---- 会话快照支持：保存/恢复各模块开关状态 ----
    def export_switches(self) -> dict[str, bool]:
        return dict(self._enabled)

    def import_switches(self, switches: dict[str, bool]) -> None:
        for name, on in (switches or {}).items():
            if name in self._enabled:
                self._enabled[name] = bool(on)
