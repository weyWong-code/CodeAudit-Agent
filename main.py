import json
import logging

from graph.workflow import build_workflow


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    final_state = build_workflow().invoke({"results": []})
    print(json.dumps(final_state, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
