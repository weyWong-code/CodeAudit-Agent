"""按项目保存 Markdown 长期记忆，任务启动时只读取文件头。"""

import hashlib
import logging
import os
from contextlib import suppress
from datetime import date
from pathlib import Path

import yaml

from harness.context_management import _write_text_atomically
from harness.skills import read_front_matter
from tools.filesystem.common import ToolError, ToolResult, failure, project_root, safe_path, success

logger = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parents[1]
MEMORY_TYPES = {
    "overview": "项目用途、技术栈和启动入口",
    "architecture": "模块划分、组件职责和依赖关系",
    "business": "核心业务流程、业务规则和关键调用关系",
}


def get_project_id(root: str | Path) -> str:
    """用目录名和规范化绝对路径的哈希前缀区分同名项目。"""
    path = project_root(root)
    normalized = os.path.normcase(str(path))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"{path.name or 'project'}_{digest[:12]}"


def _memory_dir(root: str | Path) -> Path:
    """记忆保存在智能体工程内，被分析项目的路径只用于识别项目。"""
    return REPO_ROOT / "memory" / "projects" / get_project_id(root)


def discover_memories(root: str | Path) -> dict[str, str]:
    """读取当前项目已有记忆的分类、描述和更新日期，返回提示词索引。"""
    directory = _memory_dir(root)
    index = {}
    for name in MEMORY_TYPES:
        try:
            path = safe_path(REPO_ROOT, directory / f"{name}.md")
            with path.open("rb") as source:
                metadata = read_front_matter(source)
            if metadata.get("name") != name:
                raise ValueError("记忆名称与文件名不一致。")
            description = metadata.get("description")
            if not isinstance(description, str) or not description.strip():
                raise ValueError("缺少有效的记忆描述。")
            description = " ".join(description.split())
            if metadata.get("updated_at"):
                description += f"（更新于 {metadata['updated_at']}）"
            index[name] = description
        except FileNotFoundError:
            # 首次分析时通常没有记忆，等模型决定保存时再建目录。
            continue
        except (OSError, ToolError, ValueError, yaml.YAMLError) as error:
            logger.warning("跳过记忆 %s：%s", name, error)
    return index


def read_memory(root: str | Path, memory_name: str) -> ToolResult:
    """按分类读取最新 Markdown 正文，同一任务刚写入的记忆也能立即读取。"""
    if memory_name not in MEMORY_TYPES:
        return failure(ToolError("INVALID_ARGUMENT", "记忆分类仅支持 overview、architecture、business。"))
    try:
        path = safe_path(REPO_ROOT, _memory_dir(root) / f"{memory_name}.md")
        with path.open("rb") as source:
            read_front_matter(source)
            content = source.read().decode("utf-8").strip().replace("\r\n", "\n")
    except FileNotFoundError:
        return failure(ToolError("MEMORY_NOT_FOUND", f"当前项目尚未保存 {memory_name} 记忆。"))
    except (OSError, ToolError, ValueError, yaml.YAMLError) as error:
        logger.warning("读取记忆 %s 失败：%s", memory_name, error)
        return failure(ToolError("MEMORY_READ_ERROR", f"无法读取 {memory_name} 记忆。"))

    # 正文交给已有的 L1 机制处理，超长内容可通过 read_archive 取回。
    return success({"memory_name": memory_name, "content": content}, max_output_chars=None)


def write_memory(root: str | Path, memory_name: str, content: str) -> ToolResult:
    """为指定分类生成文件头，写入完整正文，成功后只返回保存提示。"""
    if memory_name not in MEMORY_TYPES:
        return failure(ToolError("INVALID_ARGUMENT", "记忆分类仅支持 overview、architecture、business。"))
    if not content.strip():
        return failure(ToolError("INVALID_ARGUMENT", "记忆正文不能为空。"))

    metadata = {
        "name": memory_name,
        "description": MEMORY_TYPES[memory_name],
        "updated_at": date.today().isoformat(),
    }
    header = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False)
    body = content.strip().replace("\r\n", "\n")
    markdown = f"---\n{header}---\n\n{body}\n"
    try:
        directory = _memory_dir(root)
        # 逐层检查链接，确保创建子目录和写入文件都在本工程内。
        for folder in (directory.parent.parent, directory.parent, directory):
            folder.mkdir(mode=0o700, exist_ok=True)
            safe_path(REPO_ROOT, folder)
        path = directory / f"{memory_name}.md"
        with suppress(FileNotFoundError):
            safe_path(REPO_ROOT, path)
        _write_text_atomically(path, markdown)
    except (OSError, ToolError, ValueError) as error:
        logger.warning("保存记忆 %s 失败：%s", memory_name, error)
        return failure(ToolError("MEMORY_WRITE_ERROR", f"无法保存 {memory_name} 记忆。"))
    return success({"memory_name": memory_name, "message": "项目记忆已保存。"})
