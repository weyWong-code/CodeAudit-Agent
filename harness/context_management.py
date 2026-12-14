"""管理工具结果预览和较早的完整对话轮次。"""

import json
import logging
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

# 支持在 PyCharm 中直接运行本文件。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage, messages_to_dict

from tools.filesystem.common import ToolError, safe_path

logger = logging.getLogger(__name__)


def save_tool_result(task_dir: Path, content: str) -> str:
    """把原始 JSON 写到本次任务目录，写入完成后返回归档编号。"""
    return _save_archive(task_dir, content, "tool")


def _save_archive(task_dir: Path, content: str, prefix: str) -> str:
    """工具结果和旧轮次共用同一个目录，按各自的前缀编号。"""
    task_dir = task_dir.absolute()
    # Windows 临时目录可能使用短路径。只规范化工程根，保留子目录供链接检查。
    repo_root = task_dir.parent.parent.resolve()
    runtime_dir = repo_root / task_dir.parent.name
    task_dir = runtime_dir / task_dir.name
    results_dir = task_dir / "tool_results"
    # 逐层创建并校验目录，避免通过预先放置的链接跑到工程目录之外。
    for directory in (runtime_dir, task_dir, results_dir):
        directory.mkdir(mode=0o700, exist_ok=True)
        safe_path(repo_root, directory)

    number = 1
    while True:
        archive_id = f"{prefix}_{number:03d}"
        archive_path = results_dir / f"{archive_id}.json"
        if not archive_path.exists():
            break
        number += 1

    # 先写临时文件，再改名，回读工具只会找到已写完的 JSON。
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=results_dir, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(archive_path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
    return archive_id


def _history_tool_hints(response: AIMessage) -> str:
    """从本轮工具请求提取最多三条线索，方便按路径、行号或关键词找归档。"""
    hints = []
    for call in response.tool_calls:
        name = call["name"][:48].replace("\r", " ").replace("\n", " ")
        args = call["args"]
        parts = [name]
        # 只提取定位所需的参数，引号用于区分参数值和索引文字。
        for key, label in (("path", "路径"), ("query", "查询"), ("pattern", "匹配")):
            value = args.get(key)
            if not isinstance(value, str) or not value:
                continue
            if len(value) > 100:
                # 长路径还要看得到文件名，查询词只保留开头。
                if key == "path":
                    value = value[:39] + "…" + value[-60:]
                else:
                    value = value[:99] + "…"
            parts.append(f"{label}={json.dumps(value, ensure_ascii=False)}")

        start = args.get("start_line")
        end = args.get("end_line")
        line = args.get("line")
        if type(start) is int or type(end) is int:
            first_line = start if type(start) is int else 1
            last_line = end if type(end) is int else "文件末尾"
            parts.append(f"行 {first_line}–{last_line}")
        elif type(line) is int:
            parts.append(f"第 {line} 行")

        hint = " ".join(parts)
        if hint not in hints:
            hints.append(hint)
        if len(hints) == 3:
            break
    return "；".join(hints)


# L2消息层面压缩
def trim_message_history(
    messages: list[BaseMessage], task_dir: Path, archive_index: list[str]
) -> list[BaseMessage]:
    """归档较早的完整轮次，保留原始提示、任务和最近 5 轮。"""
    keep_rounds = 5
    round_starts = []
    for index, message in enumerate(messages):
        if isinstance(message, AIMessage):
            round_starts.append((index, message))
    if len(round_starts) <= keep_rounds:
        return messages

    complete_rounds = []
    for index, (start, response) in enumerate(round_starts):
        end = len(messages)
        if index + 1 < len(round_starts):
            end = round_starts[index + 1][0]
        tool_messages = messages[start + 1:end]
        expected_ids = [call["id"] for call in response.tool_calls]
        actual_ids = [message.tool_call_id for message in tool_messages if isinstance(message, ToolMessage)]
        # 一轮的工具结果必须全部齐备，权限拒绝或执行失败的回包也算结果。
        if len(tool_messages) != len(actual_ids) or actual_ids != expected_ids:
            break
        complete_rounds.append((start, end, response))

    archived_until = 0
    for start, end, response in complete_rounds[:-keep_rounds]:
        round_number = len(archive_index) + 1
        try:
            archived_round = {"round": round_number, "messages": messages_to_dict(messages[start:end])}
            content = json.dumps(archived_round, ensure_ascii=False)
            archive_id = _save_archive(task_dir, content, "history")
        except (OSError, ToolError, TypeError, ValueError) as error:
            logger.warning("[L2] 第 %s 轮归档失败，保留该轮消息：%s", round_number, error)
            break

        entry = f"第 {round_number} 轮：{archive_id}"
        hints = _history_tool_hints(response)
        if hints:
            entry += f" | {hints}"
        archive_index.append(entry)
        archived_until = end
        print(f"[L2] 第 {round_number} 轮已归档：{archive_id}")

    if archived_until == 0:
        return messages

    # 前两条固定为原始 SystemMessage 和 HumanMessage。更新一条索引，再接剩余的轮次。
    note = "早期轮次已归档。需要时用 read_archive 从 offset=0 读取，并按 next_offset 续读。\n"
    note += "\n".join(archive_index)
    retained = messages[:2]
    retained.append(HumanMessage(content=note))
    retained.extend(messages[archived_until:])
    return retained


def preview_data(value: Any, budget: int) -> Any:
    """按 JSON 字符数缩减 data。调用方至少预留 4 个字符，可用 null 兜底。"""
    if isinstance(value, list):
        preview = []
        remaining = budget - 2  # 留出 [] 的空间。
        for item in value:
            separator_chars = 2 if preview else 0
            item_budget = remaining - separator_chars
            item_json = json.dumps(item, ensure_ascii=False)
            if len(item_json) > item_budget:
                # 第一条也放不下时，尽量保留这条的部分字段。
                if not preview and item_budget >= 4:
                    first_item = preview_data(item, item_budget)
                    preview.append(first_item)
                break
            preview.append(item)
            remaining -= separator_chars + len(item_json)
        return preview

    if isinstance(value, dict):
        preview = {}
        remaining = budget - 2
        for key, item in value.items():
            key_chars = len(json.dumps(key, ensure_ascii=False)) + 2  # 键和后面的冒号、空格。
            if preview:
                key_chars += 2
            item_budget = remaining - key_chars
            if item_budget < 4:
                continue
            trimmed_item = preview_data(item, item_budget)
            preview[key] = trimmed_item
            remaining -= key_chars + len(json.dumps(trimmed_item, ensure_ascii=False))
        return preview

    if isinstance(value, str):
        preview = value[:budget - 2]
        # 引号等字符在 JSON 里需要转义，按序列化后的长度检查。
        while len(json.dumps(preview, ensure_ascii=False)) > budget:
            preview = preview[:len(preview) // 2]
        return preview

    if len(json.dumps(value, ensure_ascii=False)) <= budget:
        return value
    return None

# L1工具层面压缩
def prepare_tool_result(
    result: dict[str, Any], task_dir: Path, max_chars: int, *, tool_name: str = "工具"
) -> str:
    """按字符上限处理工具结果，并用工具名标记 L1 日志。"""
    if max_chars < 512:
        raise ValueError("工具结果上限至少为 512 字符，以容纳归档说明。")

    original = json.dumps(result, ensure_ascii=False)
    original_chars = len(original)
    if original_chars <= max_chars:
        return original

    log_prefix = f"[{tool_name}:L1]"
    try:
        archive_id = save_tool_result(task_dir, original)
    except (OSError, ToolError) as error:
        logger.warning("%s 归档失败，回传原始结果：%s", log_prefix, error)
        return original

    print(f"{log_prefix} 归档保存成功：任务 {task_dir.name}，归档 {archive_id}，原始结果 {original_chars} 字符")
    trim = {
        "trimmed": True,
        "original_chars": original_chars,
        "archive_id": archive_id,
        "message": "工具结果已裁剪，完整原始结果已归档，可调用 read_archive 分段读取。",
    }
    # 复制外层和 meta，只修改发给模型的预览。
    preview = result.copy()
    meta = result.get("meta", {}).copy()
    meta["context_trim"] = trim
    preview["meta"] = meta
    preview["data"] = None
    envelope = json.dumps(preview, ensure_ascii=False)
    if len(envelope) > max_chars:
        # 极端情况：外层字段本身就超限。保留归档索引，完整字段仍可回读。
        trim["envelope_omitted"] = True
        preview = {
            "success": result["success"],
            "data": None,
            "error": None,
            "meta": {"context_trim": trim},
        }
        if not result["success"]:
            preview["error"] = {"code": "ARCHIVED_ERROR", "message": "完整错误信息已归档。"}
        return json.dumps(preview, ensure_ascii=False)

    # 外层已给 data 放了一个 null。替换它时，这 4 个字符也可以用来放预览。
    data_budget = max_chars - len(envelope) + len("null")
    preview["data"] = preview_data(result.get("data"), data_budget)
    content = json.dumps(preview, ensure_ascii=False)
    if len(content) > max_chars:
        return envelope
    return content


def main() -> None:
    """演示小结果原样返回，以及大结果先归档再裁剪。"""
    with TemporaryDirectory() as directory:
        task_dir = Path(directory) / ".runtime" / "demo"
        max_chars = 512  # 调试时用较小上限，方便在控制台观察裁剪。

        result = {"success": True, "data": ["src/Main.java"], "error": None, "meta": {"truncated": False}}
        small_preview = prepare_tool_result(result, task_dir, max_chars, tool_name="list_files")
        print("小结果（原样返回）：", small_preview)

        result["data"] = [f"src/demo/示例{index}.java" for index in range(1, 51)]
        preview_json = prepare_tool_result(result, task_dir, max_chars, tool_name="list_files")
        preview = json.loads(preview_json)
        trim = preview["meta"]["context_trim"]
        archive_file = task_dir / "tool_results" / f"{trim['archive_id']}.json"
        print(f"\n大结果：{trim['original_chars']} 字符，裁剪后 {len(preview_json)} 字符")
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        print("归档文件（退出后自动清理）：", archive_file)


if __name__ == "__main__":
    main()
