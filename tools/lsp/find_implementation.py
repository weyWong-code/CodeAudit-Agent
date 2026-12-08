"""查找接口或方法的具体实现
。"""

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
    from pathlib import Path
    from tools.lsp.server_manager import get_server, close_servers

    root = Path(
        r"D:\utils\agent\deepagents-full-test\C83-api-java"
    ).resolve()

    path = "src/main/java/c83/UserService.java"

    try:
        server = get_server(root)
        server.client.wait_ready()

        # 同步接口文件
        interface_path = root / path
        text = interface_path.read_text(encoding="utf-8-sig")
        server.sync_document(interface_path, text)

        # 同步实现类文件
        impl_path = root / "src/main/java/c83/UserServiceImpl.java"
        text = impl_path.read_text(encoding="utf-8-sig")
        server.sync_document(impl_path, text)

        # 查询接口实现
        result = find_implementation(root, path, 3, 17)
        print(json.dumps(result, ensure_ascii=False, indent=2))

        # 查询方法实现
        result = find_implementation(root, path, 4, 9)
        print(json.dumps(result, ensure_ascii=False, indent=2))

    finally:
        close_servers()