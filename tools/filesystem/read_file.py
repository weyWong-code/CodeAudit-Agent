"""读取指定文件的源码内容
。"""

import logging
from pathlib import Path

from .common import (
    MAX_FILE_BYTES, ToolError, ToolResult, check_integer, failure,
    project_root, read_text, success,
)

logger = logging.getLogger(__name__)

# 读取源码
def read_file(
    root: str | Path,
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
    max_bytes: int = 1048576,
    max_chars: int = 50000,
) -> ToolResult:
    """读取包含两端的行区间，行号从 1 开始；超大文件返回错误，长输出截断。"""
    logger.info("执行 read_file")
    try:
        check_integer(start_line, "start_line", 1, 2147483647)
        check_integer(max_bytes, "max_bytes", 1, MAX_FILE_BYTES)
        check_integer(max_chars, "max_chars", 1, 50000)
        if end_line is not None:
            check_integer(end_line, "end_line", start_line, 2147483647)
        root = project_root(root)
        # read_text 内部统一执行路径及文件类型检查。
        file_path = root / path
        text, _ = read_text(root, file_path, max_bytes)
        lines = text.splitlines()
        stop = len(lines) if end_line is None else min(end_line, len(lines))
        output = []
        remaining = max_chars
        truncated = False
        for index in range(start_line - 1, stop):
            if remaining <= 0 or len(output) >= 1000:
                truncated = True
                break
            content = lines[index]
            output.append({"line": index + 1, "content": content[:remaining]})
            if len(content) > remaining:
                truncated = True
                break
            remaining -= len(content) + 1
        return success({
            "path": file_path.relative_to(root).as_posix(),
            "lines": output,
            "total_lines": len(lines),
        }, truncated=truncated)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"

    # 调整成你项目里实际存在的某个文件路径(相对root的路径)
    target_file = r"src\main\java\c83\Main.java"

    result = read_file(root, target_file, start_line=1, end_line=50)
    print(json.dumps(result, ensure_ascii=False, indent=2))