"""通过 JDT LS 搜索整个项目工作空间的符号。"""

import logging
from pathlib import Path

# 直接运行本文件时，将项目目录加入导入路径，方便在 PyCharm 中调试。
if __name__ == "__main__" and not __package__:
    import sys

    project_dir = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project_dir))

from tools.filesystem.common import ToolError, ToolResult, failure, project_root
from tools.lsp.server_manager import get_server, normalize_locations

logger = logging.getLogger(__name__)


def workspace_symbols(root: str | Path, query: str) -> ToolResult:
    """按 query 关键词搜索 root 工作空间，返回真实符号名称、类型和源码位置。"""
    logger.info("执行 LSP workspace/symbol")
    try:
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ToolError("INVALID_ARGUMENT", "query 必须是 1 到 2000 字符的非空关键词。")
        root = project_root(root)
        server = get_server(root)
        with server.lock:
            params = {"query": query}
            # 先查询整个工作空间，再把原始符号位置整理成统一结果。
            response = server.query("workspace/symbol", "workspaceSymbolProvider", params)
            result = normalize_locations(server, response)
            return result
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


if __name__ == "__main__":
    import json

    from tools.lsp.server_manager import close_servers

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    query = "SampleController"

    try:
        result = workspace_symbols(root, query)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        close_servers()
