"""校验 Agent 提交的任务清单。"""

from typing import Literal, TypedDict

from langchain_core.tools import tool

from tools.filesystem.common import ToolError, ToolResult, failure, success


class TodoItem(TypedDict):
    """任务清单中的一项。"""

    id: str
    content: str
    status: Literal["pending", "in_progress", "completed"]


@tool(parse_docstring=True)
def todo_write(todos: list[TodoItem]) -> ToolResult:
    """为多步分析建立或更新本次任务的计划。

    每次提交完整清单，已有事项沿用原 id。完成一项后按实际进度更新状态。
    每次最多一项 in_progress。最新清单会通过 todo_state 消息提供给后续轮次。

    Args:
        todos: 完整清单。每项包括唯一的字符串 id、事项 content 和状态 status。
            状态可以是 pending、in_progress 或 completed。
    """
    clean_todos: list[TodoItem] = []
    seen_ids: set[str] = set()
    in_progress = 0
    for item in todos:
        item_id = item["id"].strip()
        content = item["content"].strip()
        status = item["status"]
        if not item_id or not content:
            return failure(ToolError("INVALID_ARGUMENT", "待办的 id 和 content 不能为空。"))
        if item_id in seen_ids:
            return failure(ToolError("INVALID_ARGUMENT", f"待办 id 重复：{item_id}。"))
        if status == "in_progress":
            in_progress += 1
            if in_progress > 1:
                return failure(ToolError("INVALID_ARGUMENT", "最多只能有一项处于 in_progress。"))
        seen_ids.add(item_id)
        clean_todos.append({"id": item_id, "content": content, "status": status})
    return success(clean_todos, max_output_chars=None)
