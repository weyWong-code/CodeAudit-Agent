import json
import logging

from graph.workflow import build_workflow
from tools.lsp import close_servers


def main() -> None:
    # 只显示项目主动记录的 INFO，不开启第三方库的 INFO 日志。
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    for name in ("agents", "nodes", "graph", "harness", "tools"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        if not logger.handlers:
            logger.addHandler(handler)

    root = r"D:\utils\agent\test-shop-project"
    initial_state = {"root": root, "results": []}

    try:
        final_state = build_workflow().invoke(initial_state)
        print(json.dumps(final_state, ensure_ascii=False, indent=2))
    finally:
        # 工作流结束后释放当前项目的语言服务器。
        close_servers(root)


if __name__ == "__main__":
    main()
