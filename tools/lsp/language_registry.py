"""文件后缀与语言服务器的简单映射。"""

from pathlib import Path
from tools.filesystem.common import ToolError

LANGUAGES = {".java": {"language_id": "java", "server": "jdtls"}}


def get_language(path: Path) -> dict[str, str]:
    """根据源码 path 返回语言及服务器标识，不支持的后缀返回明确错误。"""
    language = LANGUAGES.get(path.suffix.lower())
    if language is None:
        raise ToolError("UNSUPPORTED_LANGUAGE", "LSP 工具当前仅支持 Java 源码。")
    return language
