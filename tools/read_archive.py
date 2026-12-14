"""根据当前任务的归档编号，按字符分段读取工具结果或旧对话。"""

import json
import re
from pathlib import Path

# 直接运行时移除 tools 目录，避免 tools/ast 遮蔽 Python 标准库 ast。
if __name__ == "__main__" and not __package__:
    import sys

    tools_dir = Path(__file__).resolve().parent
    if sys.path and Path(sys.path[0]).resolve() == tools_dir:
        sys.path.pop(0)
    sys.path.insert(0, str(tools_dir.parent))

from tools.filesystem.common import ToolError, ToolResult, failure, safe_path, success

MAX_ARCHIVE_PAGE_CHARS = 4000


def read_archive(
    task_dir: Path | None,
    archive_id: str,
    offset: int = 0,
    limit: int = MAX_ARCHIVE_PAGE_CHARS,
    *,
    max_result_chars: int | None = None,
) -> ToolResult:
    """从宿主绑定的任务目录读取归档，返回文本页和下一页的字符偏移。"""
    if type(offset) is not int or offset < 0:
        return failure(ToolError("INVALID_ARGUMENT", "offset 必须是非负整数。"))
    if type(limit) is not int or not 1 <= limit <= MAX_ARCHIVE_PAGE_CHARS:
        return failure(ToolError("INVALID_ARGUMENT", f"limit 必须在 1 到 {MAX_ARCHIVE_PAGE_CHARS} 之间。"))
    valid_id = isinstance(archive_id, str) and re.fullmatch(r"(?:tool|history)_[0-9]{3,}", archive_id)
    if task_dir is None or not valid_id:
        return failure(ToolError("ARCHIVE_NOT_FOUND", "本次任务没有这个归档编号。"))

    try:
        # 用可信的任务目录和编号拼出文件路径，再校验项目范围和链接。
        task_dir = task_dir.absolute()
        repo_root = task_dir.parent.parent.resolve()
        results_dir = repo_root / task_dir.parent.name / task_dir.name / "tool_results"
        archive_path = results_dir / f"{archive_id}.json"
        archive_path = safe_path(repo_root, archive_path)
        with archive_path.open(encoding="utf-8") as stream:
            # offset 按字符，分块跳过前面的文本，再多读一个字符判断是否还有下一页。
            remaining = offset
            while remaining > 0:
                skipped = stream.read(min(remaining, MAX_ARCHIVE_PAGE_CHARS))
                if not skipped:
                    break
                remaining -= len(skipped)
            text = stream.read(limit + 1)
    except FileNotFoundError:
        return failure(ToolError("ARCHIVE_NOT_FOUND", "本次任务没有这个归档编号。"))
    except (OSError, ValueError, ToolError):
        return failure(ToolError("ARCHIVE_READ_ERROR", "无法读取本次任务的归档。"))

    page_chars = min(limit, len(text))
    while True:
        has_more = page_chars < len(text)
        next_offset = offset + page_chars if has_more else None
        data = {
            "archive_id": archive_id,
            "offset": offset,
            "text": text[:page_chars],
            "has_more": has_more,
            "next_offset": next_offset,
        }
        result = success(data)
        # 受 Agent 的消息预算约束，避免回读一页又产生新的归档。
        if max_result_chars is None:
            return result
        result_chars = len(json.dumps(result, ensure_ascii=False))
        if result_chars <= max_result_chars:
            return result
        if page_chars == 0:
            return failure(ToolError("OUTPUT_LIMIT", "归档页的返回字段超过工具结果上限。"))
        page_chars //= 2


def main() -> None:
    """读取一条已经持久化的真实归档，方便直接在工具里打断点。"""
    repo_root = Path(__file__).resolve().parents[1]
    # 换归档时，填写 .runtime 下的任务目录名和 JSON 文件名（去掉 .json）。
    task_id = "efe4d5aaed2f47218105178309d8e21f"
    archive_id = "tool_001"
    task_dir = repo_root / ".runtime" / task_id
    offset = 400
    limit = 1000  # 调试只看一页。要读下一页，把 offset 改成上次返回的 next_offset。

    result = read_archive(task_dir, archive_id, offset=offset, limit=limit)
    print('返回结果',json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
