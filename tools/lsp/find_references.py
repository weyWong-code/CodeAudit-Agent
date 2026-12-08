"""查找指定符号的引用位置
"""

from pathlib import Path

# 直接运行本文件时，将项目目录加入导入路径，方便在 PyCharm 中调试。
if __name__ == "__main__" and not __package__:
    import sys

    project_dir = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project_dir))

from tools.filesystem.common import ToolResult
from tools.lsp.server_manager import run_position_query


def find_references(root: str | Path, path: str, line: int, column: int) -> ToolResult:
    """查询 root 内 path 的符号引用（排除声明），返回统一工具响应。

    line 从 1 开始，column 从 0 开始，按 UTF-8 字节计数。
    """
    return run_position_query(root, path, line, column, "textDocument/references", "referencesProvider")


if __name__ == "__main__":
    import json
    from tools.lsp.server_manager import close_servers

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"

    try:
        # 案例一：查询 userList 变量的引用
        result = find_references(
            root, "src/main/java/c83/Test.java", 12, 25
        )
        print("变量引用查询结果：")
        print(json.dumps(result, ensure_ascii=False, indent=2))

        # 案例二：查询 name 参数的引用
        result = find_references(
            root, "src/main/java/c83/Test.java", 14, 31
        )
        print("参数引用查询结果：")
        print(json.dumps(result, ensure_ascii=False, indent=2))

        # 案例三：查询 UserService 接口的引用
        result = find_references(
            root, "src/main/java/c83/UserService.java", 3, 17
        )
        print("接口引用查询结果：")
        print(json.dumps(result, ensure_ascii=False, indent=2))

    finally:
        close_servers()