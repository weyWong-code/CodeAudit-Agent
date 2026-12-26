"""在指定的技能目录中发现元数据，并按启动时的索引读取技能正文。"""

import logging
from pathlib import Path
from typing import BinaryIO

import yaml

from tools.filesystem.common import ToolError, ToolResult, failure, safe_path, success

logger = logging.getLogger(__name__)
SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"


def read_front_matter(source: BinaryIO) -> dict:
    """读取技能和记忆共用的 YAML 文件头，读完时文件指针停在正文开头。"""
    if source.readline().rstrip(b"\r\n") != b"---":
        raise ValueError("缺少 YAML 开始分隔线。")
    header = []
    for line in source:
        if line.rstrip(b"\r\n") == b"---":
            metadata = yaml.safe_load(b"".join(header))
            if not isinstance(metadata, dict):
                raise ValueError("YAML 文件头应包含字段和值。")
            return metadata
        header.append(line)
    raise ValueError("缺少 YAML 结束分隔线。")


def discover_skills(group: str = "") -> dict[str, str]:
    """只扫描指定分组的直接子目录，返回技能名称与描述，不读取正文。"""
    skills: dict[str, str] = {}
    try:
        skills_dir = safe_path(SKILLS_DIR.parent, SKILLS_DIR)
        skills_dir = safe_path(skills_dir, group)
        entries = sorted(skills_dir.iterdir())
    except FileNotFoundError:
        return skills
    except (OSError, ToolError) as error:
        logger.warning("无法扫描技能目录：%s", error)
        return skills

    for entry in entries:
        try:
            path = safe_path(skills_dir, entry / "SKILL.md")
            if not path.is_file():
                continue

            with path.open("rb") as source:
                metadata = read_front_matter(source)
            if metadata.get("name") != entry.name:
                raise ValueError("技能名称必须与目录名一致。")
            description = metadata.get("description")
            if not isinstance(description, str) or not description.strip():
                raise ValueError("缺少有效的技能描述。")
            skills[entry.name] = " ".join(description.split())
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ToolError, ValueError, yaml.YAMLError) as error:
            logger.warning("跳过技能 %s：%s", entry.name, error)
    return skills


def load_skill(skill_name: str, skills: dict[str, str], group: str = "") -> ToolResult:
    """按名称从发现技能时的同一分组读取正文，不回退到其他目录。"""
    if skill_name not in skills:
        return failure(ToolError("SKILL_NOT_FOUND", "未找到该技能，请使用系统提示中的技能名称。"))

    try:
        # 分组由智能体指定，模型只能提供已登记的技能名。
        skills_dir = safe_path(SKILLS_DIR.parent, SKILLS_DIR)
        skills_dir = safe_path(skills_dir, group)
        path = safe_path(skills_dir, Path(skill_name) / "SKILL.md")
        content = path.read_text(encoding="utf-8", newline="")
    except (OSError, UnicodeError, ToolError) as error:
        logger.warning("无法读取技能 %s：%s", skill_name, error)
        return failure(ToolError("SKILL_READ_ERROR", f"无法读取技能 {skill_name} 的 SKILL.md。"))

    # 完整结果交给 Agent 的 L1 处理，归档及裁剪与其他工具一致。
    return success({"name": skill_name, "content": content}, max_output_chars=None)
