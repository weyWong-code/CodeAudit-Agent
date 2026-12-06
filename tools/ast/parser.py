"""查看详细的代码树结构"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from tree_sitter import Node, Parser, Tree

from tools.filesystem.common import project_root, read_text, safe_path
from .language_registry import get_language


def parse_source(root: str | Path, path: str) -> tuple[str, str, bytes, Tree]:
    """读取 root 内的 path，返回相对路径、语言名称、UTF-8 源码字节和 Tree。"""
    root = project_root(root)
    file_path = safe_path(root, path)
    name, language = get_language(file_path)
    text, _ = read_text(root, file_path)
    # read_text 会去掉 UTF-8 BOM。所有列号及字节偏移以这份去 BOM 的源码为准。
    source = text.encode("utf-8")
    parser = Parser(language)
    tree = parser.parse(source)
    # print(tree)
    # print(tree.root_node)
    return file_path.relative_to(root).as_posix(), name, source, tree


def walk_nodes(node: Node) -> Iterator[Node]:
    """按源码顺序遍历 node 及全部子节点，返回 Node 迭代器。"""
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        # 使用栈代替递归，深层嵌套源码不会触及 Python 递归深度限制。
        for child in reversed(current.children):
            pending.append(child)


def node_text(source: bytes, node: Node | None) -> str:
    """按 node 的字节范围从 source 提取源码，缺失节点返回空字符串。"""
    if node is None:
        return ""
    return source[node.start_byte:node.end_byte].decode("utf-8")


def node_location(node: Node) -> dict[str, Any]:
    """返回 node 类型和位置，行号从 1 开始，UTF-8 字节列号从 0 开始，结束位置排除。"""
    return {
        "node_type": node.type,
        "start_line": node.start_point.row + 1,
        "start_column": node.start_point.column,
        "end_line": node.end_point.row + 1,
        "end_column": node.end_point.column,
        "start_byte": node.start_byte,
        "end_byte": node.end_byte,
    }


def file_info(path: str, language: str, tree: Tree) -> dict[str, Any]:
    """返回文件标识和语法错误位置；输入 Tree 可以包含可恢复的解析错误。"""
    errors = []
    for node in walk_nodes(tree.root_node):
        # ERROR 表示无法识别的源码，MISSING 表示解析器为恢复语法而补入的节点。
        if node.is_error or node.is_missing:
            error = node_location(node)
            error["is_missing"] = node.is_missing
            errors.append(error)
    return {
        "path": path,
        "language": language,
        "has_error": tree.root_node.has_error,
        "errors": errors,
    }
