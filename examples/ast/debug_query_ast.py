"""独立调试 query_ast，可在 PyCharm 中直接运行并设置断点。"""

import json
import logging
import sys
from pathlib import Path

# 直接运行案例文件时，将仓库根目录加入导入路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.ast import query_ast


def main() -> None:
    """以同目录 Java 案例为输入，在控制台输出工具返回的完整 JSON。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = Path(__file__).resolve().parent
    query = """
    (method_declaration
        name: (identifier) @name
        (#eq? @name "process")
    ) @method
    """
    result = query_ast(root, "Example.java", query)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
