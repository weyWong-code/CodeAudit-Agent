"""按文件名或 Glob 表达式查找文本文件。"""

import logging
from pathlib import Path

from .common import (
    MAX_RESULTS, ToolError, ToolResult, check_integer, collect_texts, failure,
    matches_pattern, project_root, scan_entries, success, validate_pattern,
)

logger = logging.getLogger(__name__)

# 查找文件
def glob_files(
    root: str | Path,
    pattern: str,
    path: str = ".",
    max_results: int = 200,
) -> ToolResult:
    """查找文本文件，例如 main.py、*.py、src/**/*.py；pattern 相对项目根目录。"""
    logger.info("执行 glob_files")
    try:
        check_integer(max_results, "max_results", 1, MAX_RESULTS)
        root = project_root(root)
        validate_pattern(pattern)
        entries, truncated = scan_entries(root, path, 100)
        entries = [entry for entry in entries if not entry[2] and matches_pattern(entry[0], root, pattern)]
        texts, skipped, limited = collect_texts(root, entries)
        paths = [entry[0].relative_to(root).as_posix() for entry in texts]
        return success(paths[:max_results], truncated=truncated or limited or len(paths) > max_results, skipped=skipped)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"

    def show(title, result):
        print(f"\n{'='*20} {title} {'='*20}")
        print(json.dumps(result, ensure_ascii=False, indent=2))

    # 场景1:找所有java文件,不限层级
    show("查找所有*.java", glob_files(root, pattern="**/*.java"))

    # 场景2:只找根目录下的文件(不递归),比如pom.xml
    show("根目录下的*.xml", glob_files(root, pattern="*.xml"))

    # 场景3:从指定子目录开始找
    show("src/main/java下的java文件", glob_files(root, pattern="**/*.java", path="src/main/java"))
