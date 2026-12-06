"""文件工具共享的路径检查、读取限制和返回格式。"""

import json
import logging
import os
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict

logger = logging.getLogger(__name__)

IGNORED_DIRS = {
    ".git", ".idea", ".venv", "venv", "node_modules", "target", "build",
    "dist", "__pycache__", ".pytest_cache", ".uv-cache",
}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 10000
MAX_RESULTS = 500
MAX_OUTPUT_CHARS = 128000


class ToolResult(TypedDict):
    """所有工具的统一结果，error 在成功时为 None。"""

    success: bool
    data: Any
    error: dict[str, str] | None
    meta: dict[str, Any]


class ToolError(Exception):
    """带有稳定错误码的可预期错误。"""

    def __init__(self, code: str, message: str, bytes_read: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.bytes_read = bytes_read


def success(data: Any, *, max_output_chars: int | None = MAX_OUTPUT_CHARS, **meta: Any) -> ToolResult:
    """构造成功结果，同时执行最后一道输出长度检查。"""
    result: ToolResult = {"success": True, "data": data, "error": None, "meta": meta}
    if max_output_chars is not None and len(json.dumps(result, ensure_ascii=False)) > max_output_chars:
        return failure(ToolError("OUTPUT_LIMIT", "结果超过输出上限，请缩小范围。"))
    return result


def failure(error: Exception) -> ToolResult:
    """将可预期异常转为结构化错误，不记录项目文件内容。"""
    code = "IO_ERROR"
    if isinstance(error, ToolError):
        code = error.code
    elif isinstance(error, (ValueError, TypeError)):
        code = "INVALID_ARGUMENT"
    logger.warning("文件工具执行失败，错误码=%s", code)
    return {"success": False, "data": None, "error": {"code": code, "message": str(error)[:1000]}, "meta": {}}


def check_integer(value: int, name: str, minimum: int, maximum: int) -> None:
    """限制整数参数，避免无界读取或结果输出。"""
    if type(value) is not int or not minimum <= value <= maximum:
        raise ToolError("INVALID_ARGUMENT", f"{name} 必须是 {minimum} 到 {maximum} 之间的整数。")


def project_root(root: str | Path) -> Path:
    """将调用方授权的项目根目录规范化。"""
    resolved = Path(root).resolve(strict=True)
    if not resolved.is_dir():
        raise ToolError("INVALID_PATH", "项目根路径必须是目录。")
    return resolved


def safe_path(root: Path, path: str | Path, *, allow_ignored: bool = False) -> Path:
    """拒绝越界路径及所有符号链接、Windows junction。"""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    # 先检查词法路径，再检查解析路径，避免链接或 .. 绕过授权范围。
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        raise ToolError("PATH_OUTSIDE_ROOT", "路径超出授权项目根目录。") from None
    current = root
    for part in relative.parts:
        if part == "..":
            raise ToolError("PATH_OUTSIDE_ROOT", "路径不能包含 ..。")
        if not allow_ignored and part in IGNORED_DIRS:
            raise ToolError("IGNORED_PATH", "路径位于默认忽略目录内。")
        current = current / part
        if current.is_symlink() or current.is_junction():
            raise ToolError("SYMLINK_NOT_ALLOWED", "跳过符号链接和 junction。")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ToolError("PATH_OUTSIDE_ROOT", "路径超出授权项目根目录。")
    return resolved


def scan_entries(
    root: Path, path: str, max_depth: int,
) -> tuple[list[tuple[Path, int, bool]], bool]:
    """迭代遍历目录，直接子项深度为 1，最多检查一万个条目。"""
    start = safe_path(root, path)
    if start.is_file():
        return [(start, 0, False)], False
    if not start.is_dir():
        raise ToolError("INVALID_PATH", "只支持普通文件和目录。")
    entries: list[tuple[Path, int, bool]] = []
    pending = [(start, 0)]
    visited = 0
    depth_limited = False
    while pending:
        directory, depth = pending.pop()
        if depth >= max_depth:
            depth_limited = True
            continue
        directory = safe_path(root, directory)
        with os.scandir(directory) as children:
            for child in children:
                visited += 1
                if visited > MAX_ENTRIES:
                    return sorted(entries), True
                child_path = Path(child.path)
                if child.name in IGNORED_DIRS or child.is_symlink() or child_path.is_junction():
                    continue
                is_dir = child.is_dir(follow_symlinks=False)
                if is_dir or child.is_file(follow_symlinks=False):
                    entries.append((child_path, depth + 1, is_dir))
                if is_dir:
                    pending.append((child_path, depth + 1))
    return sorted(entries), depth_limited


def read_text(root: Path, path: Path, max_bytes: int = MAX_FILE_BYTES) -> tuple[str, int]:
    """有界读取 UTF-8（含 BOM）文本，二进制及其他编码返回明确错误。"""
    path = safe_path(root, path)
    if not path.is_file():
        raise ToolError("INVALID_PATH", "目标必须是普通文件。")
    with path.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ToolError("FILE_TOO_LARGE", "文件超过单次读取大小限制。", len(content))
    if b"\x00" in content or any(byte < 9 or 13 < byte < 32 for byte in content):
        raise ToolError("BINARY_FILE", "跳过二进制文件。", len(content))
    try:
        return content.decode("utf-8-sig"), len(content)
    except UnicodeDecodeError:
        raise ToolError("UNSUPPORTED_ENCODING", "文件不是有效 UTF-8 文本。", len(content)) from None


def collect_texts(
    root: Path, entries: list[tuple[Path, int, bool]],
) -> tuple[list[tuple[Path, str, int]], dict[str, int], bool]:
    """读取候选文本；累计读取量受限，跳过原因供调用方展示。"""
    texts: list[tuple[Path, str, int]] = []
    skipped: dict[str, int] = {}
    total = 0
    for path, _, is_dir in entries:
        if is_dir:
            continue
        # 给剩余预算留一个字节，用来判断读取是否被截断。
        remaining = MAX_TOTAL_BYTES - total - 1
        if remaining <= 0:
            return texts, skipped, True
        try:
            text, size = read_text(root, path, min(MAX_FILE_BYTES, remaining))
            total += size
            texts.append((path, text, size))
        except (OSError, ToolError) as error:
            code = "IO_ERROR"
            if isinstance(error, ToolError):
                code = error.code
                total += error.bytes_read
                if code == "FILE_TOO_LARGE" and remaining < MAX_FILE_BYTES:
                    return texts, skipped, True
            else:
                # I/O 错误可能发生于读取中途，保守计入本次最大读取量。
                total += min(MAX_FILE_BYTES, remaining) + 1
            skipped[code] = skipped.get(code, 0) + 1
    return texts, skipped, False


def validate_pattern(pattern: str) -> None:
    """在工具入口检查一次 Glob 参数，匹配每个文件时直接复用。"""
    if not isinstance(pattern, str) or not pattern or "\\" in pattern or pattern.startswith("/") or ".." in pattern.split("/") or ":" in pattern:
        raise ToolError("INVALID_ARGUMENT", "请使用根目录内的 POSIX Glob 表达式。")


def matches_pattern(path: Path, root: Path, pattern: str) -> bool:
    """无斜杠时按任意层级文件名匹配，有斜杠时按根目录相对路径匹配。"""
    relative = path.relative_to(root).as_posix()
    if "/" not in pattern:
        relative = path.name
    return PurePosixPath(relative).full_match(pattern)
