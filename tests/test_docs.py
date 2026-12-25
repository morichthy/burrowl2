"""文档与代码的形式一致性（docs/DOCUMENTATION_MAINTENANCE.md "自动检查"）。

只能发现形式上的不一致；语义变化仍要按维护闭环人工核对。
"""
import re
import sys
from pathlib import Path

from burrowl.interfaces.mcp import SESSION_ARG
from burrowl.interfaces.registry import load

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "AGENTS.md", ROOT / "ARCHITECTURE.md", *sorted((ROOT / "docs").rglob("*.md")),
        *sorted((ROOT / "skills").rglob("*.md")), *sorted((ROOT / ".claude" / "skills").rglob("*.md"))]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def test_relative_links_resolve():
    broken = []
    for doc in DOCS:
        if doc.parent.name == "model":
            continue  # 研究目录的快照，保持原文；其中的链接指向研究目录里的同级文件
        for target in LINK.findall(doc.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not (doc.parent / target).exists():
                broken.append(f"{doc.relative_to(ROOT)} → {target}")
    assert not broken, "死链：\n" + "\n".join(broken)


def test_architecture_covers_every_source_file():
    """每个源文件都要出现在 ARCHITECTURE 的模块影响表中（写文件路径，或写所在目录加 /** 通配）。"""
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    table = text[text.index("## 模块影响表"):text.index("## 状态由谁负责")]
    missing = []
    for path in sorted((ROOT / "src" / "burrowl").rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or "web" in path.relative_to(ROOT / "src" / "burrowl").parts:
            continue
        rel = path.relative_to(ROOT / "src" / "burrowl").as_posix()
        if rel.endswith("__init__.py") and rel != "__init__.py" and path.stat().st_size < 200:
            continue  # 只有一行说明的包标记文件
        parents = [rel.rsplit("/", i)[0] + "/**" for i in range(1, rel.count("/") + 1)]
        if f"`{rel}`" not in table and not any(f"`{p}`" in table for p in parents):
            missing.append(rel)
    assert not missing, "这些源文件没有出现在 ARCHITECTURE 的模块影响表中：\n" + "\n".join(missing)


def test_skills_only_mention_agent_callable_tools():
    """Skill 中写成 `xxx_yyy` 或 xxx_yyy( 的 burrowl 工具必须存在，而且 agent 可调用（read / write）。"""
    ops = load()
    agent_tools = {s.tool_name for s in ops.values() if s.effect in ("read", "write")}
    all_tools = {s.tool_name for s in ops.values()}
    problems = []
    for doc in sorted((ROOT / "skills").rglob("*.md")):
        for name in set(re.findall(r"`([a-z]+_[a-z_0-9]+)", doc.read_text(encoding="utf-8"))):
            if name in agent_tools or name == SESSION_ARG:  # reading_session 是 MCP 层给每个工具加的参数，不是工具
                continue
            if name in all_tools:
                problems.append(f"{doc.name}: {name} 只能由人使用，Skill 不应让 agent 调用")
            elif name.split("_")[0] in {s.name.split(".")[0] for s in ops.values()}:
                problems.append(f"{doc.name}: 工具 {name} 不存在")
    assert not problems, "\n".join(problems)


def test_ops_reference_is_current():
    sys.path.insert(0, str(ROOT / "tools"))
    import gen_reference  # noqa: PLC0415

    for path, fn in gen_reference.OUTPUTS:
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        assert current == fn(), f"{path.relative_to(ROOT)} 已过期：运行 uv run python tools/gen_reference.py"


def test_agent_install_guide_is_complete(tmp_path, monkeypatch):
    """给 AI 的接入步骤：占位符全部填上，示例 JSON 与脚本合法；发布说明和安装程序指向同一条命令。"""
    import json  # noqa: PLC0415

    from burrowl.interfaces import agent_setup, hooks, install  # noqa: PLC0415

    root = tmp_path / "有 空格"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "burrowl.cmd").write_text("", encoding="ascii")
    monkeypatch.setenv("BURROWL_HOME", str(root / "current"))
    text = agent_setup.guide()
    assert set(re.findall(r"\{\{[^}]*\}\}", text)) == {"{{…}}"}  # 只剩开头解释占位符的那两处
    blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", text, re.S)]
    assert blocks[0] == install.mcp_config()
    configured = blocks[1]["hooks"]
    for name, event in {"SessionStart": "session-start", "PreCompact": "pre-compact", "PostCompact": "post-compact",
                        "UserPromptSubmit": "prompt", "Stop": "stop"}.items():
        hook = configured[name][0]["hooks"][0]  # 程序 + 参数，不经过 shell：PowerShell 与 Git Bash 都能跑
        assert hook["command"] == sys.executable and hook["args"][-2:] == ["hook", event]
        assert hook.get("asyncRewake", False) is (event == "post-compact")
    assert set(hooks.EVENTS) - {"compact-summary"} == {c[0]["hooks"][0]["args"][-1] for c in configured.values()}
    assert f'"{(root / "bin" / "burrowl.cmd").as_posix()}" hook' in text
    assert "`compact-summary`" in text and "拿不到压缩摘要" in text and "不会自动更新" in text
    assert "不支持自动核对" in text  # 不支持的客户端要明确告诉用户
    compile(re.search(r"```python\n(.*?)```", text, re.S)[1], "wrapper", "exec")
    for flag in ("--file", "--print", "--project"):
        assert flag in text
    assert "agent-setup --guide" in agent_setup.prompt()
    for path, needed in (("packaging/RELEASE_TEMPLATE.md", "agent-setup --guide"), ("README.md", "agent-setup --prompt"),
                         ("packaging/setup.ps1", "agent-setup --prompt")):
        assert needed in (ROOT / path).read_text(encoding="utf-8-sig"), path


def test_reading_rules_match_skill():
    """阅读会话的交互规则只有一份来源（设计稿 18 D-61）：RULES 第 8 节与代码里的逐字相同。"""
    from burrowl.services import reading_rules

    text = (ROOT / "skills" / "RULES.md").read_text(encoding="utf-8")
    assert reading_rules.FULL in text and "\n".join(reading_rules.RECHECK) in text
