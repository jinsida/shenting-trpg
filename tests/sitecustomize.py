""" 测试套件密闭引导（仅测试进程，不改产品默认）。

加载方式（实测）：``python -B tests/test_x.py`` 时 Python 在启动早期导入
sitecustomize，此时脚本目录尚未进入 sys.path，故本文件不会被自动导入；
必须让 tests/ 进入启动时的 sys.path（例如运行器设置
``PYTHONPATH=<目标树>/tests`` 后仍用 ``python -B tests/test_x.py``），
或由脚本显式 ``import sitecustomize``。

本文件不直接 import config——部分测试会先设环境变量再 import config；
改为装一个导入钩子，在测试进程首次导入 config 完成后，把
``config.TUNABLE["observability"]["enabled"]`` 默认改为 False，避免测试
把观测日志写进目标树 logs/observability。

- 产品默认不变：config.py / engine/settings.py 缺省仍为 enabled=True；
- 开关法：测试需要时可在此后显式设 True 覆盖；
- 若 config 重新导入（importlib.reload），钩子仍会在加载后落回 False。
"""
import importlib.abc
import importlib.machinery
import sys


def _disable_observability(config_module):
    try:
        tunable = getattr(config_module, "TUNABLE", None)
        if isinstance(tunable, dict):
            obs = tunable.get("observability")
            if not isinstance(obs, dict):
                obs = {}
                tunable["observability"] = obs
            obs["enabled"] = False
    except Exception:
        # 引导绝不因观测配置形状异常而阻断测试进程。
        pass


class _LoaderProxy(importlib.abc.Loader):
    def __init__(self, wrapped):
        self._wrapped = wrapped

    def create_module(self, spec):
        return self._wrapped.create_module(spec)

    def exec_module(self, module):
        self._wrapped.exec_module(module)
        if module.__name__ == "config":
            _disable_observability(module)


class _ConfigImportHook(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "config":
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path, target)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _LoaderProxy(spec.loader)
        return spec


if not any(isinstance(f, _ConfigImportHook) for f in sys.meta_path):
    sys.meta_path.insert(0, _ConfigImportHook())
