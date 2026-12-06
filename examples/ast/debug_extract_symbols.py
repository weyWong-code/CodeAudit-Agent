"""独立调试 extract_symbols，可在 PyCharm 中直接运行并设置断点。"""

import json
import logging
import sys
from pathlib import Path

# 直接运行案例文件时，将仓库根目录加入导入路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.ast import extract_symbols


def main() -> None:
    """以同目录 Java 案例为输入，在控制台输出工具返回的完整 JSON。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = Path(__file__).resolve().parent
    result = extract_symbols(root, "Example.java")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
