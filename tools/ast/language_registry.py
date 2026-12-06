"""将源码后缀映射到 Tree-sitter 语言对象。"""

from pathlib import Path

from tree_sitter import Language
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python

from tools.filesystem.common import ToolError

# language() 返回语法包的 C 接口，Language 将它包装为 Python 可用对象。
LANGUAGES = {
    "java": Language(tree_sitter_java.language()),
    "python": Language(tree_sitter_python.language()),
    "javascript": Language(tree_sitter_javascript.language()),
}
EXTENSIONS = {
    ".java": "java",
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}


def get_language(path: Path) -> tuple[str, Language]:
    """根据 path 后缀返回语言名称及 Language 对象，未知后缀抛出明确错误。"""
    name = EXTENSIONS.get(path.suffix.lower())
    if name is None:
        raise ToolError("UNSUPPORTED_LANGUAGE", f"暂不支持文件后缀 {path.suffix}。")
    return name, LANGUAGES[name]
