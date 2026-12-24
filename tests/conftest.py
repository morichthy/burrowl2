from pathlib import Path

import pytest

from burrowl.core.actor import Actor
from burrowl.interfaces import install
from burrowl.services.workspace import Workspace


@pytest.fixture(autouse=True)
def no_models(tmp_path_factory, monkeypatch):
    """测试默认看不到本机的模型目录：检索只走词法路（设计稿 06 AC-03）。要用真实模型的测试自己改回。"""
    monkeypatch.setenv("BURROWL_MODELS_DIR", str(tmp_path_factory.mktemp("no-models")))


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "data")
    yield w
    w.close()


@pytest.fixture
def human():
    return Actor("human:tester", "human", "ses_01JC0000000000000000000001")


@pytest.fixture
def ai():
    return Actor("ai:test", "ai", "ses_01JC0000000000000000000002")


PUMP_LOG = """# 2号泵巡检记录

2号泵出口压力 0.82 MPa，波动 ±0.05 MPa。

入口阀 V-301 开度 60%。

| 时间 | 压力 MPa |
|---|---|
| 10:00 | 0.82 |
| 10:05 | 0.87 |
"""


@pytest.fixture
def pump_log(ws, human):
    return ws.artifacts.register(human, kind="log", source_class="local", text=PUMP_LOG, title="2号泵巡检")


@pytest.fixture(autouse=True)
def agent_home(tmp_path_factory, monkeypatch):
    """测试不碰真实的用户级说明文件（设计稿 18 D-23）：agent 家目录指到临时目录。"""
    home = tmp_path_factory.mktemp("agent-home")
    monkeypatch.setenv("BURROWL_AGENT_HOME", str(home))
    monkeypatch.delenv("BURROWL_HOME", raising=False)  # 外面设了也不去写那个安装的记录
    record = tmp_path_factory.mktemp("install") / "burrowl-install.json"  # 写过哪些说明文件记在安装记录里，也隔离
    real = install._record_path
    monkeypatch.setattr(install, "_record_path",
                        lambda: record if install.install_root() == Path.home() / ".burrowl2-dev" else real())
    return home


@pytest.fixture(autouse=True)
def no_fixed_session(monkeypatch):
    """测试不受外面设置的 BURROWL_SESSION 影响。"""
    monkeypatch.delenv("BURROWL_SESSION", raising=False)
