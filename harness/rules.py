"""本地 YAML 规则文档目录与只读查阅，用于人工证据复核。"""

import logging
from pathlib import Path

import yaml

# 兼容在 PyCharm 中直接运行本文件。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.filesystem.common import ToolError, ToolResult, failure, safe_path, success

logger = logging.getLogger(__name__)
RULES_DIR = Path(__file__).resolve().parents[1] / "rules" / "java"


def discover_rules() -> dict[str, str]:
    """只读取文档头部，返回规则文件的名称和简短描述。"""
    catalog: dict[str, str] = {}
    try:
        root = safe_path(RULES_DIR.parent.parent, RULES_DIR)
        entries = sorted(root.glob("*.yaml"))
    except (OSError, ToolError) as error:
        logger.warning("无法读取规则目录：%s", error)
        return catalog

    for entry in entries:
        try:
            path = safe_path(root, entry)
            if not path.is_file():
                continue

            # name 和 description 位于文件开头。按行读取，避免解码正文。
            header = []
            with path.open("rb") as source:
                for line in source:
                    if line.startswith((b"schema_version:", b"rules:")):
                        break
                    header.append(line)
            metadata = yaml.safe_load(b"".join(header))
            if not isinstance(metadata, dict) or metadata.get("name") != path.stem:
                raise ValueError("规则名称必须与文件名一致")
            description = metadata.get("description")
            if not isinstance(description, str) or not description.strip():
                raise ValueError("缺少有效的规则描述")
            catalog[metadata["name"]] = " ".join(description.split())
        except (OSError, ValueError, ToolError, yaml.YAMLError) as error:
            logger.warning("跳过规则文档 %s：%s", entry.name, error)
    return catalog


def load_rules(rule_name: str, rules: dict[str, str]) -> ToolResult:
    """按名称读取索引中的规则文档，成功返回名称和 YAML 原文，失败返回错误信息。"""
    if not isinstance(rule_name, str) or rule_name not in rules:
        return failure(ToolError("RULE_NOT_FOUND", "未登记的规则名称。"))
    if not rule_name or rule_name in {'.', '..'} or any(c in rule_name for c in '/\\:'):
        return failure(ToolError("INVALID_ARGUMENT", "无效的规则名称。"))
    try:
        # 发现后文件可能被移动或替换，读取时重新检查目录和文件。
        root = safe_path(RULES_DIR.parent.parent, RULES_DIR)
        path = safe_path(root, f"{rule_name}.yaml")
        if not path.is_file():
            return failure(ToolError("RULE_READ_ERROR", "规则文档不是普通文件。"))
        content = path.read_text(encoding="utf-8", newline="")
        data = yaml.safe_load(content)
    except (OSError, ToolError, ValueError, yaml.YAMLError):
        return failure(ToolError("RULE_READ_ERROR", f"无法读取或解析规则文档 {rule_name}。"))

    # 将原有的完整结构校验放在按需读取时，返回时保留原文及注释。
    if not isinstance(data, dict) or data.get("name") != rule_name:
        return failure(ToolError("RULE_READ_ERROR", "规则名称与索引不一致。"))
    if not isinstance(data.get("rules"), list):
        return failure(ToolError("RULE_READ_ERROR", "规则文档缺少有效的 rules 列表。"))
    return success({"name": rule_name, "content": content}, max_output_chars=None)


if __name__ == "__main__":
    catalog = discover_rules()
    for name, description in catalog.items():
        print(f"{name}: {description}")
