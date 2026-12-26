"""验证技能发现、工具权限以及 AnalyzerAgent 中的披露流程。"""

import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from pytest import MonkeyPatch

from agents import analyzer_agent
from harness import skills
from tools.registry import build_tools


def test_discover_skills_only_reads_front_matter(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """即使正文不能解码，也可以读取有效的 YAML 元数据。"""
    skills_dir = tmp_path / "skills"
    folder = skills_dir / "example"
    folder.mkdir(parents=True)
    path = folder / "SKILL.md"
    path.write_bytes(b"---\nname: example\ndescription: Short description\n---\n\xff")
    broken = skills_dir / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("---\nname: broken\n---\nBody", encoding="utf-8")
    monkeypatch.setattr(skills, "SKILLS_DIR", skills_dir)

    catalog = skills.discover_skills()

    assert catalog == {"example": "Short description"}
    assert skills.load_skill("example", catalog)["error"]["code"] == "SKILL_READ_ERROR"


def test_registry_loads_only_discovered_skills(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """工具仅接收名称，使用启动时的技能索引，拒绝未知名称和路径。"""
    skills_dir = tmp_path / "skills"
    folder = skills_dir / "example"
    folder.mkdir(parents=True)
    content = "---\r\nname: example\r\ndescription: 项目分析方法\r\n---\r\n\r\n# 详细步骤\r\n"
    (folder / "SKILL.md").write_text(content, encoding="utf-8", newline="")
    monkeypatch.setattr(skills, "SKILLS_DIR", skills_dir)
    tools = {tool.name: tool for tool in build_tools(tmp_path)}
    load_skill = tools["load_skill"]
    assert len(tools) == 17
    assert set(load_skill.tool_call_schema.model_json_schema()["properties"]) == {"skill_name"}
    expected = {"success": True, "data": {"name": "example", "content": content}, "error": None, "meta": {}}
    assert load_skill.invoke({"skill_name": "example"}) == expected
    assert load_skill.invoke({"skill_name": "example"}) == expected

    late = skills_dir / "late"
    late.mkdir()
    (late / "SKILL.md").write_text(content.replace("example", "late"), encoding="utf-8", newline="")
    for name in ("late", "../example", "unknown", str(folder)):
        result = load_skill.invoke({"skill_name": name})
        assert result["error"]["code"] == "SKILL_NOT_FOUND"


def test_analyzer_skill_directory(tmp_path: Path) -> None:
    """AnalyzerAgent 只能发现和读取自己目录下的技能，分组不对模型开放。"""
    catalog = skills.discover_skills("analyzer")
    assert set(catalog) == {"project-analysis", "python-analysis", "report-generation"}
    tools = build_tools(tmp_path, skill_group="analyzer")
    load = next(item for item in tools if item.name == "load_skill")
    assert set(load.args) == {"skill_name"}
    for name in catalog:
        result = load.invoke({"skill_name": name})
        assert result["success"] and result["data"]["name"] == name
    for name in ("evidence-review", "../evidence-review"):
        assert load.invoke({"skill_name": name})["error"]["code"] == "SKILL_NOT_FOUND"


def test_analyzer_never_falls_back_to_parent(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """同名技能移除后，不从上一级目录加载替代内容。"""
    base = tmp_path / "skills"
    monkeypatch.setattr(skills, "SKILLS_DIR", base)
    for folder in (base, base / "analyzer"):
        path = folder / "example" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: example\ndescription: 示例\n---\n正文", encoding="utf-8")
    catalog = skills.discover_skills("analyzer")
    assert catalog == {"example": "示例"}
    (base / "analyzer" / "example" / "SKILL.md").unlink()
    assert skills.load_skill("example", catalog, "analyzer")["error"]["code"] == "SKILL_READ_ERROR"


def test_analyzer_adds_index_and_loads_skill_through_tool_loop(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """用模拟模型验证索引随系统提示保留，按需加载的完整正文通过 L1 归档。"""
    skill_name = "python-analysis"
    skill_path = skills.SKILLS_DIR / "analyzer" / skill_name / "SKILL.md"
    original_content = skill_path.read_text(encoding="utf-8", newline="")
    task_dir = tmp_path / ".runtime" / "skills-test"
    turn = 0

    def invoke(messages, *, timeout):
        nonlocal turn
        turn += 1
        system_message = messages[0]
        assert isinstance(system_message, SystemMessage)
        assert f"- {skill_name} — " in system_message.content
        assert "- evidence-review — " not in system_message.content
        assert "# Python 项目分析\n" not in system_message.content
        if turn == 1:
            assert len(messages) == 2
            return AIMessage(content="", tool_calls=[
                {"name": "load_skill", "args": {"skill_name": skill_name}, "id": "load-python"},
            ])
        reply = messages[-1]
        assert isinstance(reply, ToolMessage)
        assert reply.name == "load_skill" and reply.tool_call_id == "load-python"
        preview = json.loads(reply.content)
        assert preview["success"]
        archive_id = preview["meta"]["context_trim"]["archive_id"]
        archived = json.loads((task_dir / "tool_results" / f"{archive_id}.json").read_text(encoding="utf-8"))
        assert archived["data"]["content"] == original_content
        return AIMessage(content="已查看 Python 项目分析技能。")

    model = SimpleNamespace(model_name="local-test-model", bind_tools=lambda _: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(analyzer_agent, "init_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(analyzer_agent, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(analyzer_agent, "uuid4", lambda: SimpleNamespace(hex="skills-test"))
    monkeypatch.setattr(analyzer_agent, "MAX_TOOL_RESULT_CHARS", 512)
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "256000")
    monkeypatch.setenv("CONTEXT_COMPACT_RATIO", "1")

    assert analyzer_agent.analyze_project(tmp_path, "如何启动 Python 项目？", max_rounds=2) == "已查看 Python 项目分析技能。"
    assert turn == 2
