"""验证 TodoWrite 持久化与上下文裁剪之间的状态一致性。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agents import analyzer_agent
from harness import context_management
from tools.todo_write import TodoItem


def test_todo_state_updates_only_after_disk_write(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    task_dir = root / ".runtime" / "todo-test"
    todo_file = task_dir / "todos.json"
    initial = [
        {"id": "1", "content": "Locate entry point", "status": "in_progress"},
        {"id": "2", "content": "List modules", "status": "pending"},
    ]
    updated = [{"id": "2", "content": "List modules", "status": "completed"}]
    proposed_lists = [initial, [initial[0], initial[0]], updated, updated]
    expected_lists = [initial, initial, initial, updated]
    expected_success = [True, False, False, True]
    original_replace = Path.replace
    replace_attempts = 0

    def replace_with_one_failure(source, destination):
        nonlocal replace_attempts
        if destination == todo_file:
            replace_attempts += 1
            if replace_attempts == 2:
                raise PermissionError("simulated disk write failure")
        return original_replace(source, destination)

    round_number = 0

    def invoke(messages, *, timeout):
        nonlocal round_number
        snapshots = [message for message in messages if message.name == "todo_state"]
        if round_number == 0:
            assert snapshots == []
            assert not todo_file.exists()
        else:
            expected = expected_lists[round_number - 1]
            assert len(snapshots) == 1
            assert json.loads(snapshots[0].content) == expected
            assert json.loads(todo_file.read_text(encoding="utf-8")) == expected
            reply = messages[-1]
            assert isinstance(reply, ToolMessage)
            assert reply.tool_call_id == f"todo-{round_number}"
            result = json.loads(reply.content)
            assert result["success"] is expected_success[round_number - 1]
            if result["success"]:
                assert result["data"] == {"message": "清单已更新"}
            if round_number == 3:
                assert "simulated disk write failure" in result["error"]

        if round_number == len(proposed_lists):
            return AIMessage(content="done")
        todos = proposed_lists[round_number]
        round_number += 1
        return AIMessage(content="", tool_calls=[
            {"name": "todo_write", "args": {"todos": todos}, "id": f"todo-{round_number}"},
        ])

    model = SimpleNamespace(
        model_name="local-test-model",
        bind_tools=lambda _: SimpleNamespace(invoke=invoke),
    )
    monkeypatch.setattr(analyzer_agent, "REPO_ROOT", root)
    monkeypatch.setattr(analyzer_agent, "uuid4", lambda: SimpleNamespace(hex="todo-test"))
    monkeypatch.setattr(analyzer_agent, "init_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(Path, "replace", replace_with_one_failure)
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "256000")
    monkeypatch.setenv("CONTEXT_COMPACT_RATIO", "1")

    assert analyzer_agent.analyze_project(root, "Test TodoWrite", max_rounds=5) == "done"
    assert replace_attempts == 3
    assert list(task_dir.iterdir()) == [todo_file]


def test_todo_state_survives_l2_and_l3(tmp_path, monkeypatch):
    trace_event = Mock()
    monkeypatch.setattr(context_management, "trace_event", trace_event)
    task_dir = tmp_path / ".runtime" / "todo-test"
    todos: list[TodoItem] = [{"id": "1", "content": "Check the entry point", "status": "in_progress"}]
    messages = [
        SystemMessage(content="Analyze the project"),
        HumanMessage(content="Find the entry point"),
        HumanMessage(content="Previous summary", name="context_summary"),
    ]
    context_management.update_todo_state(messages, todos)
    snapshot = messages[3]
    # 当前 L2 窗口为 10 轮，第 11 轮结束后才会归档第一轮。
    for number in range(1, 12):
        call_id = f"call-{number}"
        messages.append(AIMessage(content="", tool_calls=[
            {"name": "project_stats", "args": {}, "id": call_id},
        ]))
        messages.append(ToolMessage(content=f"Round {number}: " + "evidence " * 160, tool_call_id=call_id))

    archive_index = []
    trimmed = context_management.trim_message_history(messages, task_dir, archive_index)
    assert len(archive_index) == 1
    assert sum(isinstance(message, AIMessage) for message in trimmed) == 10
    assert trimmed[4] is snapshot

    invoke = Mock(return_value=AIMessage(content="Updated summary"))
    model = SimpleNamespace(model_name="local-test-model", invoke=invoke)
    compacted = context_management.compact_context(
        trimmed,
        task_dir,
        archive_index,
        model,
        message_tokens=context_management.estimate_context_tokens(trimmed, model),
        deadline=time.perf_counter() + 20,
        usage_totals={},
    )
    summary_input = json.loads(invoke.call_args.args[0][1].content)
    assert summary_input["previous_summary"] == "Previous summary"
    assert len(archive_index) == 9
    # L3 归档了另 8 轮，但只有第一次归档属于 L2。
    trace_event.assert_called_once_with(
        "L2 History Trim",
        before={"before_rounds": 11},
        after={"after_rounds": 10, "archived_rounds": 1, "archive_ids": ["history_001"]},
    )
    assert sum(isinstance(message, AIMessage) for message in compacted) == 2
    assert compacted[2].name == "context_summary"
    assert compacted[2].content == "Updated summary"
    assert [message for message in compacted if message.name == "todo_state"] == [snapshot]
    assert compacted[4] is snapshot


def test_todo_reminder_after_twenty_rounds_without_update(tmp_path, monkeypatch, capsys):
    initial = [{"id": "1", "content": "Find entry point", "status": "pending"}]
    active = [{**initial[0], "status": "in_progress"}]
    completed = [{**initial[0], "status": "completed"}]
    writes = {1: initial, 4: active, 8: active * 2, 45: completed}
    reminder_rounds = []
    retried_requests = []
    round_number = 1

    def invoke(messages, *, timeout):
        nonlocal round_number
        if any(message.name == "todo_reminder" for message in messages):
            reminder_rounds.append(round_number)
        if round_number == 25:
            retried_requests.append(messages)
            if len(retried_requests) == 1:
                raise RuntimeError("temporary model failure")
        if round_number == 46:
            return AIMessage(content="done")

        todos = writes.get(round_number)
        reply = AIMessage(content="", tool_calls=[{
            "name": "todo_write" if todos is not None else "project_stats",
            "args": {"todos": todos} if todos is not None else {},
            "id": f"call-{round_number}",
        }])
        round_number += 1
        return reply

    model = SimpleNamespace(model_name="local-test-model", bind_tools=lambda _: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(analyzer_agent, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(analyzer_agent, "init_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(analyzer_agent, "MODEL_RETRY_DELAY", 0)
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "256000")
    monkeypatch.setenv("CONTEXT_COMPACT_RATIO", "1")

    assert analyzer_agent.analyze_project(tmp_path, "Test TodoWrite reminders", max_rounds=46) == "done"
    assert reminder_rounds == [25, 25, 45]
    assert retried_requests[0] is retried_requests[1]
    logs = capsys.readouterr().out
    round_markers = [line for line in logs.splitlines() if line.startswith("--- 第 ")]
    expected_markers = []
    for logged_round in range(1, 47):
        expected_markers.append(f"--- 第 {logged_round} 轮开始执行 ---")
        expected_markers.append(f"--- 第 {logged_round} 轮执行结束 ---")
    assert round_markers == expected_markers
    assert "[TodoWrite][仅日志]" not in logs
    assert logs.count("[TodoWrite] 第 25 轮提醒模型核对进度") == 1
    assert logs.count("[TodoWrite] 第 45 轮提醒模型核对进度") == 1
    assert logs.count("[TodoWrite] 清单已更新") == 3
    task_dir = next((tmp_path / ".runtime").iterdir())
    archives = list((task_dir / "tool_results").glob("history_*.json"))
    assert archives
    assert all("todo_reminder" not in path.read_text(encoding="utf-8") for path in archives)
