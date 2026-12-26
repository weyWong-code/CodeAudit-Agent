"""将代码分析、归档回读、任务规划、技能和项目记忆注册为 LangChain 工具。"""

from pathlib import Path

# 支持在 PyCharm 中直接运行本文件，也支持 python -m tools.registry。
if __name__ == "__main__" and not __package__:
    import sys

    tools_dir = Path(__file__).resolve().parent
    # 直接运行脚本时先移除脚本目录，避免 tools/ast 遮蔽标准库 ast。
    if sys.path and Path(sys.path[0]).resolve() == tools_dir:
        sys.path.pop(0)
    sys.path.insert(0, str(tools_dir.parent))

from langchain_core.tools import BaseTool, tool

from harness import memory
from harness.skills import discover_skills, load_skill as read_skill
from tools import ast, filesystem, lsp
from tools.filesystem.common import ToolResult, project_root
from tools.read_archive import MAX_ARCHIVE_PAGE_CHARS
from tools.read_archive import read_archive as read_task_archive
from tools.todo_write import todo_write

"""
其中 12 个代码分析工具覆盖文件查找、语法分析和语义关系分析。
文件类：核心作用：找到代码、读取代码。     代码在哪里？写了什么？
AST类：核心作用：理解代码由什么组成，代码树。    代码是什么结构？
LSP类：核心作用：理解代码之间的关系，语义调用链路分析   代码之间是什么关系？
"""

def build_tools(
    root: str | Path,
    *,
    task_dir: Path | None = None,
    archive_result_max_chars: int | None = None,
    skills: dict[str, str] | None = None,
    skill_group: str = "",
) -> list[BaseTool]:
    """绑定项目根目录、任务归档目录和技能索引，返回 17 个 LangChain 工具。"""
    # 包装函数从外层读取授权目录，工具参数只声明模型可以填写的字段。
    authorized_root = project_root(root)
    skill_catalog = discover_skills(skill_group) if skills is None else skills

    # 文件类
    @tool(parse_docstring=True)
    def list_files(path: str = ".") -> ToolResult:
        """想知道项目或子目录里有哪些文件和子目录时，用此工具查看目录结构。

        返回各层条目的相对路径、类型和层级，包含隐藏条目，链接只列出本身。只找特定文件名或后缀时用 glob_files。

        Args:
            path: 要查看的目录，相对于项目根目录，默认 . 表示查看整个项目。
        """
        return filesystem.list_files(authorized_root, path)

    @tool(parse_docstring=True)
    def read_file(
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
        max_bytes: int = 1048576,
        max_chars: int = 50000,
    ) -> ToolResult:
        """知道文件在哪，想看源码或某行附近的内容时，用此工具读取 UTF-8 文本。

        返回文件路径、总行数和带行号的内容，每次最多返回 1000 行，截断时会标记 meta.truncated。

        Args:
            path: 要读取的文件，相对于项目根目录。
            start_line: 从这一行开始读，包含该行，范围 1 到 2147483647，默认 1。
            end_line: 读到这一行为止，包含该行，范围 start_line 到 2147483647，默认 None 表示读到文件末尾。
            max_bytes: 整个文件允许的最大字节数，范围 1 到 2097152，默认 1048576，文件超过上限会报错。
            max_chars: 最多返回多少字符的文本，范围 1 到 50000，默认 50000。
        """
        return filesystem.read_file(authorized_root, path, start_line, end_line, max_bytes, max_chars)

    @tool(parse_docstring=True)
    def glob_files(pattern: str, path: str = ".", max_results: int = 200) -> ToolResult:
        """按文件名、后缀或带通配符的路径找文件，适合找 pom.xml 或一批 Java 源码。

        返回匹配且可读取的文本文件的相对路径。要搜文件里的文字，用 grep_code。

        Args:
            pattern: 文件名或 Glob 表达式，如 pom.xml、*.java、src/**/*.py。含 / 时按相对项目根目录的路径匹配，否则只看文件名。
            path: 从哪里查找，可填项目内的相对目录或文件路径，默认 . 表示从项目根目录找。
            max_results: 最多返回多少条路径，范围 1 到 500，默认 200。
        """
        return filesystem.glob_files(authorized_root, pattern, path, max_results)

    @tool(parse_docstring=True)
    def grep_code(
        query: str,
        path: str = ".",
        regex: bool = False,
        case_sensitive: bool = True,
        pattern: str = "*",
        max_results: int = 100,
    ) -> ToolResult:
        """按关键词或正则搜索文件内容，适合找配置项、日志文字或某个名字出现的地方。

        返回文件相对路径、匹配的那一行及其行号（从 1 开始）。要查找方法调用等语法结构，用 query_ast。

        Args:
            query: 要找的关键词或正则表达式，必须是 1 到 2000 个字符的单行字符串。
            path: 从哪里搜索，可填项目内的相对目录或文件路径，默认 . 表示从项目根目录搜。
            regex: 默认 False，按原样搜索 query。传 True 时把 query 当作正则表达式。
            case_sensitive: 默认 True，区分大小写。传 False 时忽略大小写。
            pattern: 只搜匹配此 Glob 的文件，默认 *。含 / 时按相对项目根目录的路径匹配，否则只看文件名。
            max_results: 最多返回多少条匹配行，范围 1 到 500，默认 100。
        """
        return filesystem.grep_code(authorized_root, query, path, regex, case_sensitive, pattern, max_results)

    @tool(parse_docstring=True)
    def project_stats(path: str = ".") -> ToolResult:
        """想了解项目有多大、主要用哪些语言时，用此工具统计。

        返回读到的文本文件数、字节数、行数和按文件后缀统计的语言分布，行数包含注释和空行。要看具体文件路径，用 list_files 或 glob_files。

        Args:
            path: 要统计的范围，可填项目内的相对目录或文件路径，默认 . 表示从项目根目录统计。
        """
        return filesystem.project_stats(authorized_root, path)

    # AST类
    @tool(parse_docstring=True)
    def parse_ast(path: str) -> ToolResult:
        """深入查看单个文件的语法树，适合弄清代码怎么嵌套，快速看类和方法则用 extract_symbols。

        返回完整节点表，包括节点类型、节点编号、父节点编号和从 1 开始的起止行。语法错误另有从 0 开始的 UTF-8 字节列号和文件偏移，结束位置不计入范围。

        Args:
            path: 要解析的源码文件，相对于项目根目录，支持 .java、.py、.js、.jsx、.mjs、.cjs。
        """
        return ast.parse_ast(authorized_root, path)

    @tool(parse_docstring=True)
    def extract_symbols(path: str) -> ToolResult:
        """快速看懂一个源码文件的结构，例如有哪些类和方法、方法有哪些参数。

        返回符号、所属范围和源码位置，以及可提取的注解、导入和继承关系，要看完整语法树用 parse_ast。行号从 1 开始，列号和文件偏移从 0 开始按 UTF-8 字节计数，结束位置不计入范围。

        Args:
            path: 要查看结构的源码文件，相对于项目根目录，支持 .java、.py、.js、.jsx、.mjs、.cjs。
        """
        return ast.extract_symbols(authorized_root, path)

    @tool(parse_docstring=True)
    def query_ast(path: str, query: str) -> ToolResult:
        """在单个源码文件中按语法结构精确查找，例如找方法调用或条件语句，普通文字搜索用 grep_code。

        返回按匹配分组的节点类型、捕获名、代码片段和位置，行号从 1 开始，列号从 0 开始按 UTF-8 字节计数。语法错误另有从 0 开始的文件字节偏移，结束位置不计入范围。

        Args:
            path: 要查询的源码文件，相对于项目根目录，支持 .java、.py、.js、.jsx、.mjs、.cjs。
            query: 必须是适用于该文件语言的合法、非空 Tree-sitter Query 表达式，例如查找 Java 方法用 (method_declaration) @method。
        """
        return ast.query_ast(authorized_root, path, query)

    # LSP类
    @tool(parse_docstring=True)
    def find_definition(path: str, line: int, column: int) -> ToolResult:
        """查找 Java 代码符号在哪里定义，适合从一个方法调用跳到它的声明，支持跨文件查询。

        返回定义处的相对文件路径和位置。返回行号从 1 开始，列号从 0 开始按 UTF-8 字节计数，结束位置不计入范围。

        Args:
            path: 当前看到该符号的 Java 文件，相对于项目根目录。
            line: 符号所在行，从 1 开始，须在文件行号范围内。
            column: 符号所在列，从行首按 UTF-8 字节计数，从 0 开始，须落在字符边界上。
        """
        return lsp.find_definition(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def find_references(path: str, line: int, column: int) -> ToolResult:
        """查找指定的 Java 方法、类或变量在项目里哪里被用到，适合查看有哪些调用方或使用方。

        返回同一个符号被使用时的相对文件路径和位置，排除声明位置。返回行号从 1 开始，列号从 0 开始按 UTF-8 字节计数，结束位置不计入范围。

        Args:
            path: 当前看到该符号的 Java 文件，相对于项目根目录。
            line: 符号所在行，从 1 开始，须在文件行号范围内。
            column: 符号所在列，从行首按 UTF-8 字节计数，从 0 开始，须落在字符边界上。
        """
        return lsp.find_references(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def find_implementation(path: str, line: int, column: int) -> ToolResult:
        """查找 Java 接口或方法的具体实现，适合已经看到声明、想接着看哪个类或方法实现了它。

        返回实现处的相对文件路径和位置。返回行号从 1 开始，列号从 0 开始按 UTF-8 字节计数，结束位置不计入范围。

        Args:
            path: 当前看到该接口或方法的 Java 文件，相对于项目根目录。
            line: 接口或方法名所在行，从 1 开始，须在文件行号范围内。
            column: 接口或方法名所在列，从行首按 UTF-8 字节计数，从 0 开始，须落在字符边界上。
        """
        return lsp.find_implementation(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def workspace_symbols(query: str) -> ToolResult:
        """知道 Java 类、接口或方法的名字，但不知道文件在哪时，按名称查找项目里已索引的代码符号。

        注释和普通字符串里的同名文字不会作为符号返回。返回源码路径和位置，以及可用的符号名和类型，行号从 1 开始，列号从 0 开始按 UTF-8 字节计数，结束位置不计入范围。

        Args:
            query: 要找的符号名称关键词，例如 UserService，须非空，最多 2000 个字符。
        """
        return lsp.workspace_symbols(authorized_root, query)

    @tool(parse_docstring=True)
    def read_archive(archive_id: str, offset: int = 0, limit: int = MAX_ARCHIVE_PAGE_CHARS) -> ToolResult:
        """按需读取本次任务归档的原始工具结果或历史消息。

        当工具结果被裁剪且现有信息不足时，使用
        meta.context_trim 中的 archive_id 读取原始工具结果。

        当需要回看较早的历史消息时，使用历史归档索引中的 archive_id。
        如果现有信息已经足够，则无需调用本工具。

        返回文本片段、has_more 和 next_offset。
        当 has_more 为 true 且仍需更多信息时，使用 next_offset 继续读取。

        Args:
            archive_id: 工具裁剪提示或历史索引中的编号，例如 tool_001 或 history_001。
            offset: 起始字符偏移量，从 0 开始，默认 0。
            limit: 单次最多读取的字符数。省略时使用单页上限，也可填写更小的正整数。
                受上下文长度限制，实际返回的字符数可能小于该值。
        """
        return read_task_archive(task_dir, archive_id, offset, limit, max_result_chars=archive_result_max_chars)

    @tool(parse_docstring=True)
    def load_skill(skill_name: str) -> ToolResult:
        """需要某项分析或报告指导时，按名称读取系统提示中列出的技能。

        返回所选技能的完整 Markdown。先根据描述选择相关技能，需要回看时可再次调用。

        Args:
            skill_name: 系统提示中列出的技能名称，例如 project-analysis。
        """
        return read_skill(skill_name, skill_catalog, skill_group)

    @tool(parse_docstring=True)
    def read_memory(memory_name: str) -> ToolResult:
        """按需读取当前项目已保存的长期记忆，返回指定分类的 Markdown 正文。

        历史知识可能过期，重要结论需要结合当前源码核实。

        Args:
            memory_name: 记忆分类，可选 overview（项目概况）、architecture（架构）、business（业务）。
        """
        return memory.read_memory(authorized_root, memory_name)

    @tool(parse_docstring=True)
    def write_memory(memory_name: str, content: str) -> ToolResult:
        """保存当前项目中已确认、值得长期复用的知识，成功后返回保存提示。

        不存在则创建，存在则覆盖。
        更新已有记忆前，先调用 read_memory 读取原文，
        保留仍然有效的信息，合并新知识，修正过期内容。

        Args:
            memory_name: 记忆分类，可选 overview（项目概况）、architecture（架构）、business（业务）。
            content: 该分类的完整 Markdown 正文，保留关键文件和符号依据，省略 YAML 文件头。
        """
        return memory.write_memory(authorized_root, memory_name, content)

    return [
        list_files, read_file, glob_files, grep_code, project_stats,
        parse_ast, extract_symbols, query_ast,
        find_definition, find_references, find_implementation, workspace_symbols,
        read_archive, todo_write, load_skill, read_memory, write_memory,
    ]


if __name__ == "__main__":
    import json

    # 用仓库内已有的文本文件测试，入口可以在不同工作目录下运行。
    root = Path(__file__).resolve().parents[1]
    registered_tools = build_tools(root)
    print(f"注册工具总数：{len(registered_tools)}")

    expected_names = {
        "list_files", "read_file", "glob_files", "grep_code", "project_stats",
        "parse_ast", "extract_symbols", "query_ast",
        "find_definition", "find_references", "find_implementation", "workspace_symbols",
        "read_archive", "todo_write", "load_skill", "read_memory", "write_memory",
    }
    tools_by_name = {}
    for registered_tool in registered_tools:
        tools_by_name[registered_tool.name] = registered_tool
        schema = registered_tool.tool_call_schema.model_json_schema()
        print(f"\n工具名称：{registered_tool.name}")
        print(f"工具描述：{registered_tool.description}")
        print("参数 Schema：")
        print(json.dumps(schema, ensure_ascii=False, indent=2))
        assert "root" not in schema["properties"], f"{registered_tool.name} 暴露了 root 参数"

    assert len(registered_tools) == 17 and set(tools_by_name) == expected_names, "工具注册不完整"
    assert set(tools_by_name["read_archive"].args) == {"archive_id", "offset", "limit"}
    assert set(tools_by_name["load_skill"].args) == {"skill_name"}
    assert set(tools_by_name["read_memory"].args) == {"memory_name"}
    assert set(tools_by_name["write_memory"].args) == {"memory_name", "content"}
    print("注册验证通过，所有工具的 Schema 均不包含 root 参数。")

    arguments = {"path": "pyproject.toml", "end_line": 2}
    result = tools_by_name["read_file"].invoke(arguments)
    assert result["success"], result["error"]
    assert result == filesystem.read_file(root, "pyproject.toml", end_line=2), "包装工具与原始工具结果不一致"
    print("read_file.invoke() 验证通过：")
    print(json.dumps(result, ensure_ascii=False, indent=2))
