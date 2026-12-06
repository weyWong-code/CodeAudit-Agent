"""统计项目文件及文本行数。"""

import logging
from pathlib import Path

from .common import (
    ToolError, ToolResult, collect_texts, failure, project_root,
    scan_entries, success,
)

logger = logging.getLogger(__name__)
LANGUAGES = {
    ".py": "Python", ".java": "Java", ".js": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".c": "C", ".h": "C",
    ".cpp": "C++", ".cs": "C#", ".go": "Go", ".rs": "Rust",
    ".php": "PHP", ".rb": "Ruby", ".sh": "Shell", ".sql": "SQL",
}

# 统计项目规模
def project_stats(root: str | Path, path: str = ".") -> ToolResult:
    """返回已读取文本的文件数、字节数、物理行数及语言分布；代码行数包含注释和空行。"""
    logger.info("执行 project_stats")
    try:
        root = project_root(root)
        entries, truncated = scan_entries(root, path, 100)
        texts, skipped, limited = collect_texts(root, entries)
        languages: dict[str, dict[str, int]] = {}
        total_lines = 0
        code_lines = 0
        total_bytes = 0
        for file_path, text, size in texts:
            language = LANGUAGES.get(file_path.suffix.lower(), "Other")
            lines = len(text.splitlines())
            if language not in languages:
                languages[language] = {"files": 0, "lines": 0, "bytes": 0}
            languages[language]["files"] += 1
            languages[language]["lines"] += lines
            languages[language]["bytes"] += size
            total_lines += lines
            total_bytes += size
            if language != "Other":
                code_lines += lines
        data = {
            "file_count": len(texts),
            "total_lines": total_lines,
            "code_lines": code_lines,
            "total_bytes": total_bytes,
            "languages": languages,
        }
        return success(
            data, truncated=truncated or limited, skipped=skipped,
            line_count_method="physical_lines_including_comments_and_blanks",
        )
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)

if __name__ == "__main__":
    result = project_stats(
        root = r"D:\utils\agent\deepagents-full-test\C83-api-java",
        path=r"src\main\java\c83\Main.java"
    )
    print(result)