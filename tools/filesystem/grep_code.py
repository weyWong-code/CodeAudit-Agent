"""使用 grep 搜索代码，不可用时直接使用 Python re。"""

import bisect
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .common import (
    MAX_RESULTS, ToolError, ToolResult, check_integer, collect_texts, failure,
    matches_pattern, project_root, scan_entries, success, validate_pattern,
)

logger = logging.getLogger(__name__)

# 搜索代码内容
def search_text(
    text: str, query: str, regex: bool, case_sensitive: bool,
    limit: int, expression: re.Pattern[str],
) -> tuple[list[dict[str, Any]], str]:
    """搜索已经过路径校验的文本快照，子进程不接收项目文件路径。"""
    executable = shutil.which("rg")
    if executable:
        # 行号格式避免 JSON 为同一行的每次匹配生成大量 submatches。
        command = [
            executable, "--no-config", "--line-number", "--no-heading",
            "--color", "never", "--text", "--max-count", str(limit),
        ]
        if not regex:
            command.append("--fixed-strings")
        if not case_sensitive:
            command.append("--ignore-case")
        command.extend(["--regexp", query, "-"])
        # 通过 stdin 传入快照，避免 rg 自行遍历或跟随链接。
        process = subprocess.run(
            command, input=text.encode("utf-8"), capture_output=True,
            check=False,
        )
        if process.returncode in (0, 1):
            matches = []
            for line in process.stdout.decode("utf-8").splitlines():
                number, _, content = line.partition(":")
                matches.append({
                    "line": int(number), "content": content[:1000],
                    "content_truncated": len(content) > 1000,
                })
            return matches, "ripgrep"
        logger.info("ripgrep 无法处理此次查询，使用 Python 搜索")
    # 降级搜索直接复用入口编译的表达式，只处理已读取的文本。
    matches = []
    for number, line in enumerate(text.splitlines(), start=1):
        if expression.search(line):
            matches.append({
                "line": number, "content": line[:1000],
                "content_truncated": len(line) > 1000,
            })
            if len(matches) >= limit:
                break
    return matches, "python"


def grep_code(
    root: str | Path,
    query: str,
    path: str = ".",
    regex: bool = False,
    case_sensitive: bool = True,
    pattern: str = "*",
    max_results: int = 100,
) -> ToolResult:
    """逐行搜索并返回相对路径及 1 起始行号；ripgrep 不支持的正则降级为 Python re。"""
    logger.info("执行 grep_code")
    try:
        check_integer(max_results, "max_results", 1, MAX_RESULTS)
        if not isinstance(query, str) or not query or len(query) > 2000 or "\n" in query or "\r" in query:
            raise ToolError("INVALID_ARGUMENT", "query 必须为 1 到 2000 字符的单行字符串。")
        # 编译一次，同时验证正则语法并供降级搜索使用。
        flags = 0 if case_sensitive else re.IGNORECASE
        expression = re.compile(query if regex else re.escape(query), flags)
        root = project_root(root)
        validate_pattern(pattern)
        entries, truncated = scan_entries(root, path, 100)
        entries = [entry for entry in entries if not entry[2] and matches_pattern(entry[0], root, pattern)]
        texts, skipped, limited = collect_texts(root, entries)
        snapshots = []
        starts = []
        paths = []
        total_lines = 0
        for file_path, text, _ in texts:
            lines = text.splitlines()
            if not lines:
                continue
            starts.append(total_lines)
            paths.append(file_path.relative_to(root).as_posix())
            snapshots.append("\n".join(lines) + "\n")
            total_lines += len(lines)
        if not snapshots:
            return success([], truncated=truncated or limited, skipped=skipped, backend="none")
        matches, backend = search_text(
            "".join(snapshots), query, regex, case_sensitive,
            max_results + 1, expression,
        )
        items = []
        output_chars = 0
        output_limited = False
        for match in matches[:max_results]:
            index = bisect.bisect_right(starts, match["line"] - 1) - 1
            output_chars += len(paths[index]) + len(match["content"]) + 100
            if output_chars > 50000:
                output_limited = True
                break
            items.append({
                "path": paths[index], "line": match["line"] - starts[index],
                "content": match["content"],
                "content_truncated": match["content_truncated"],
            })
        return success(
            items, skipped=skipped, backend=backend,
            truncated=truncated or limited or output_limited or len(matches) > max_results,
        )
    except (re.error, RecursionError) as error:
        return failure(ToolError("INVALID_REGEX", str(error)))
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"

    def show(title, result):
        print(f"\n{'='*20} {title} {'='*20}")
        print(json.dumps(result, ensure_ascii=False, indent=2))

    # 场景1:普通关键词搜索,不区分大小写,只在java文件里搜
    show(
        "搜索@RestController",
        grep_code(root, query="temporary", pattern="**/*.java", case_sensitive=False),
    )

    # 场景2:正则搜索,比如找所有的接口方法注解(@GetMapping/@PostMapping等)
    show(
        "正则搜索Mapping注解",
        grep_code(root, query=r"finally", pattern="**/*.java", regex=True),
    )

    # 场景3:搜索一个大概率搜不到的关键词,看空结果长什么样
    show(
        "搜索不存在的关键词",
        grep_code(root, query="这个关键词一定搜不到_xyz123"),
    )

