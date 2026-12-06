"""查询接口或方法的实现，复用共享 Java LSP 会话。"""

from pathlib import Path

# 直接运行本文件时，将项目目录加入导入路径，方便在 PyCharm 中调试。
if __name__ == "__main__" and not __package__:
    import sys

    project_dir = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project_dir))

from tools.filesystem.common import ToolResult
from tools.lsp.server_manager import run_position_query


def find_implementation(root: str | Path, path: str, line: int, column: int) -> ToolResult:
    """查询 root 内 path 的接口或方法实现，返回统一工具响应。

    line 从 1 开始，column 从 0 开始，按 UTF-8 字节计数。
    """
    return run_position_query(root, path, line, column, "textDocument/implementation", "implementationProvider")


if __name__ == "__main__":
    import json

    from tools.lsp.server_manager import close_servers

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    path = "src/main/java/c83/Test.java"
    # 第 14 行 addUser 方法；此示例没有接口/重写关系，结果可能为空。
    # 调试接口实现时，将行列改为目标接口或抽象方法的位置。
    line = 14
    column = 16

    try:
        result = find_implementation(root, path, line, column)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        close_servers()
