"""按指定的语法结构表达式，在语法树里精确查找匹配的位置。"""
import logging
from pathlib import Path

from tree_sitter import Query, QueryCursor, QueryError

from tools.filesystem.common import ToolError, ToolResult, failure, success
from .language_registry import LANGUAGES
from .parser import file_info, node_location, node_text, parse_source

logger = logging.getLogger(__name__)


def query_ast(root: str | Path, path: str, query: str) -> ToolResult:
    """用 query 查询 root 内的 path，返回按匹配分组的捕获名称、位置和源码。"""
    logger.info("执行 query_ast")
    try:
        if not isinstance(query, str) or not query.strip():
            raise ToolError("INVALID_QUERY", "query 必须是非空的 Tree-sitter Query 表达式。")
        relative_path, language, source, tree = parse_source(root, path)
        expression = Query(LANGUAGES[language], query)
        # QueryCursor 执行已编译的 Query，matches 保留多捕获之间的配对关系。
        cursor = QueryCursor(expression)
        matches = []
        for pattern_index, groups in cursor.matches(tree.root_node):
            captures = []
            for capture_name, nodes in groups.items():
                for node in nodes:
                    capture = node_location(node)
                    capture["capture_name"] = capture_name
                    capture["text"] = node_text(source, node)
                    captures.append(capture)
            captures.sort(key=lambda item: (item["start_byte"], item["capture_name"]))
            # 字节偏移用于内部排序；排序完成后移除，减少返回给模型的字段。
            for capture in captures:
                del capture["start_byte"]
                del capture["end_byte"]
            matches.append({"pattern_index": pattern_index, "captures": captures})
        if cursor.did_exceed_match_limit:
            raise ToolError("QUERY_LIMIT", "查询超过 Tree-sitter 匹配容量，请缩小表达式范围。")
        data = file_info(relative_path, language, tree)
        data["matches"] = matches
        return success(data)
    except QueryError as error:
        return failure(ToolError("INVALID_QUERY", str(error)))
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    target_file = r"src\main\java\c83\Test.java"


    query1 = """
   (method_invocation
  object: (identifier) @call.object
  name: (identifier) @call.method
  (#eq? @call.object "userList"))
    """
    result = query_ast(root, target_file, query1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
