"""验证长期记忆的项目隔离、按需读取、覆盖写入和 Agent 接入。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from agents import analyzer_agent
from harness import memory
from tools.registry import build_tools


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把测试记忆和归档都放入临时工程。"""
    directory = tmp_path.resolve() / "agent"
    directory.mkdir()
    monkeypatch.setattr(memory, "REPO_ROOT", directory)
    monkeypatch.setattr(analyzer_agent, "REPO_ROOT", directory)
    return directory


def test_memory_isolated_by_project(repo: Path, tmp_path: Path) -> None:
    """同名项目独立保存，工具只暴露分类和正文。"""
    first = tmp_path / "first" / "shop"
    second = tmp_path / "second" / "shop"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    first_tools = {tool.name: tool for tool in build_tools(first)}
    second_tools = {tool.name: tool for tool in build_tools(second)}
    assert set(first_tools["read_memory"].args) == {"memory_name"}
    assert set(first_tools["write_memory"].args) == {"memory_name", "content"}
    assert memory.discover_memories(first) == {}
    assert not (repo / "memory").exists()

    args = {"memory_name": "overview"}
    content = "# 项目概况\n\n启动入口见 app.py"
    result = first_tools["write_memory"].invoke({**args, "content": content})
    assert result["success"]
    assert "content" not in result["data"]
    assert first_tools["read_memory"].invoke(args)["data"]["content"] == content
    assert second_tools["read_memory"].invoke(args)["error"]["code"] == "MEMORY_NOT_FOUND"
    assert memory.discover_memories(second) == {}
    assert not list(first.iterdir())
    assert memory.get_project_id(first) == memory.get_project_id(first / ".." / "shop")
    assert memory.get_project_id(first) != memory.get_project_id(second)


def test_write_replace_and_failure(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """成功时全量替换，非法参数和写盘失败都保留上一次的完整内容。"""
    root = tmp_path
    assert memory.write_memory(root, "business", "旧流程")["success"]
    assert memory.write_memory(root, "business", "新流程")["success"]
    directory = repo / "memory" / "projects" / memory.get_project_id(root)
    path = directory / "business.md"
    assert "旧流程" not in path.read_text(encoding="utf-8")
    assert "更新于" in memory.discover_memories(root)["business"]
    for name in ("../overview", "business.md", "other"):
        assert memory.write_memory(root, name, "内容")["error"]["code"] == "INVALID_ARGUMENT"
        assert memory.read_memory(root, name)["error"]["code"] == "INVALID_ARGUMENT"
    assert not memory.write_memory(root, "business", "  ")["success"]

    def fail_replace(source, destination):
        raise PermissionError("模拟替换失败")

    monkeypatch.setattr(Path, "replace", fail_replace)
    assert memory.write_memory(root, "business", "未完成")["error"]["code"] == "MEMORY_WRITE_ERROR"
    assert memory.read_memory(root, "business")["data"]["content"] == "新流程"
    assert list(directory.iterdir()) == [path]


def test_discovery_reads_only_metadata(repo: Path, tmp_path: Path) -> None:
    """正文损坏不影响索引，缺少文件头的记忆不会注入系统提示。"""
    memory.write_memory(tmp_path, "architecture", "模块")
    directory = repo / "memory" / "projects" / memory.get_project_id(tmp_path)
    with (directory / "architecture.md").open("ab") as stream:
        stream.write(b"\xff")
    (directory / "overview.md").write_text("缺少文件头", encoding="utf-8")
    assert list(memory.discover_memories(tmp_path)) == ["architecture"]
    assert memory.read_memory(tmp_path, "architecture")["error"]["code"] == "MEMORY_READ_ERROR"


def test_agent_memory_across_tasks(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟模型在首次任务写入，第二次任务根据系统索引请求正文。"""
    content = "入口位于 example_unique_entry.py"
    requests = []

    def invoke(messages, *, timeout):
        requests.append(list(messages))
        if len(requests) == 1:
            return AIMessage(content="", tool_calls=[{
                "id": "save", "name": "write_memory",
                "args": {"memory_name": "overview", "content": content},
            }])
        if len(requests) == 3:
            return AIMessage(content="", tool_calls=[{
                "id": "load", "name": "read_memory", "args": {"memory_name": "overview"},
            }])
        return AIMessage(content="完成")

    model = SimpleNamespace(model_name="local-test-model", bind_tools=lambda tools: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(analyzer_agent, "init_chat_model", lambda **kwargs: model)
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "256000")
    monkeypatch.setenv("CONTEXT_COMPACT_RATIO", "1")
    assert analyzer_agent.analyze_project(tmp_path, "记录入口", max_rounds=2) == "完成"
    assert analyzer_agent.analyze_project(tmp_path, "查阅入口", max_rounds=2) == "完成"
    assert "暂无历史记忆" in requests[0][0].content
    assert requests[1][-1].tool_call_id == "save"
    assert json.loads(requests[1][-1].content)["success"]
    prompt = requests[2][0]
    assert isinstance(prompt, SystemMessage)
    assert "- overview — " in prompt.content
    assert content not in prompt.content
    reply = requests[3][-1]
    assert isinstance(reply, ToolMessage) and reply.tool_call_id == "load"
    assert json.loads(reply.content)["data"]["content"] == content
