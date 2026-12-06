"""完整查看授权项目内的目录结构。"""

import logging
import os
from pathlib import Path

from .common import ToolError, ToolResult, failure, project_root, safe_path, success

logger = logging.getLogger(__name__)

# 查看目录
def list_files(root: str | Path, path: str = ".") -> ToolResult:
    """递归列出指定目录的全部条目，包含隐藏文件；链接仅展示，不跟随。"""
    logger.info("执行 list_files")
    try:
        root = project_root(root)
        directory = safe_path(root, path, allow_ignored=True)
        if not directory.is_dir():
            raise ToolError("INVALID_PATH", "path 必须是目录。")

        items = []
        pending = [(directory, 0)]
        while pending:
            directory, depth = pending.pop()
            directory = safe_path(root, directory, allow_ignored=True)
            with os.scandir(directory) as children:
                for child in children:
                    child_path = Path(child.path)
                    # 链接本身属于目录结构。只展示链接，避免循环或访问根目录外部。
                    if child.is_symlink():
                        entry_type = "symlink"
                    elif child_path.is_junction():
                        entry_type = "junction"
                    elif child.is_dir(follow_symlinks=False):
                        entry_type = "directory"
                        pending.append((child_path, depth + 1))
                    elif child.is_file(follow_symlinks=False):
                        entry_type = "file"
                    else:
                        entry_type = "other"

                    # depth 仅用于展示层级，直接子项为 1。
                    items.append({
                        "path": child_path.relative_to(root).as_posix(),
                        "type": entry_type,
                        "depth": depth + 1,
                    })

        items.sort(key=lambda item: item["path"])
        return success(items, max_output_chars=None, total_entries=len(items))
    except (OSError, ValueError, TypeError, ToolError) as error:
        # 遍历失败时明确返回错误，避免将不完整结构作为成功结果。
        return failure(error)


if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    result = list_files(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
