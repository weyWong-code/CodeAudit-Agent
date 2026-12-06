"""LangChain 适配层，授权根目录由宿主绑定，不暴露给模型。"""

from pathlib import Path

from langchain_core.tools import BaseTool, tool

from tools import ast, filesystem, lsp
from tools.filesystem.common import ToolResult, project_root


def _restrict_arguments(registered_tools: list[BaseTool]) -> list[BaseTool]:
    """为自动生成的参数 Schema 禁止额外字段，返回配置后的工具列表。"""
    for registered_tool in registered_tools:
        # Schema 来自 @tool；只调整额外参数策略，避免 root 等未声明参数被静默接受。
        schema = registered_tool.args_schema
        schema.model_config["extra"] = "forbid"
        schema.model_rebuild(force=True)
    return registered_tools


def create_filesystem_tools(root: str | Path) -> list[BaseTool]:
    """为一个授权项目创建五个工具，普通 Python 调用无需加载本模块。"""
    authorized_root = project_root(root)

    # 根目录保存在闭包中，模型可见的函数签名只包含工具自身参数。
    @tool(parse_docstring=True)
    def list_files(path: str = ".") -> ToolResult:
        """浏览指定目录的完整结构，适合初次了解目录布局或查看子模块。

        返回全部层级的路径、类型和深度，包含隐藏目录与二进制文件，链接仅展示。
        已知文件名或后缀时使用 glob_files，按源码内容找位置时使用 grep_code。
        目录可能较大，可用 path 指定具体子目录。

        Args:
            path: 授权项目内的相对目录路径，默认 . 表示整个项目。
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
        """读取已知文件的 UTF-8 文本并附带行号，适合查看实现细节或搜索结果附近的上下文。

        文件位置未知时先用 glob_files 或 grep_code 定位。超过 max_bytes 的文件返回错误。
        输出过长时截断并标记 meta.truncated，可按行缩小读取范围。

        Args:
            path: 授权项目内的相对文件路径。
            start_line: 起始行号，从 1 开始且包含该行，默认 1。
            end_line: 结束行号，包含该行且应不小于 start_line，默认 None 表示到文件末尾。
            max_bytes: 文件读取字节上限，范围 1 到 2097152，默认 1048576；按行读取仍受整文件大小限制。
            max_chars: 返回文本字符上限，范围 1 到 50000，默认 50000。
        """
        return filesystem.read_file(authorized_root, path, start_line, end_line, max_bytes, max_chars)

    @tool(parse_docstring=True)
    def glob_files(pattern: str, path: str = ".", max_results: int = 200) -> ToolResult:
        """按文件名、后缀或 Glob 表达式定位文本文件，适合查找入口、配置或某类源码文件。

        返回匹配路径。搜索文件内容使用 grep_code，查看完整目录布局使用 list_files。
        跳过公共忽略目录、二进制及不满足读取条件的文件，结果限制见 meta。

        Args:
            pattern: 文件名或 Glob，例如 pom.xml、*.java、src/**/*.py；路径分隔符使用 /。带 / 时相对项目根目录匹配。
            path: 授权项目内的相对搜索路径，默认 .，可指定子目录或单个文件。
            max_results: 返回路径数量上限，范围 1 到 500，默认 200。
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
        """按关键词或正则逐行搜索代码，适合定位 API 使用、配置项或错误信息。

        返回路径、行号和匹配行，可用 read_file 继续查看上下文。
        文件名查找使用 glob_files，已知文件中的精确语法结构查询使用 query_ast。
        优先使用 ripgrep，必要时使用 Python re；跳过公共忽略目录及不可读取文本。

        Args:
            query: 非空单行关键词或正则表达式，最多 2000 字符。
            path: 授权项目内的相对搜索路径，默认 .，可指定子目录或单个文件。
            regex: 是否按正则解释 query，默认 False 表示字面关键词。
            case_sensitive: 是否区分大小写，默认 True。
            pattern: 文件名 Glob 过滤条件，例如 *.java，默认 *；带 / 时相对项目根目录匹配。
            max_results: 返回匹配行数量上限，范围 1 到 500，默认 100。
        """
        return filesystem.grep_code(authorized_root, query, path, regex, case_sensitive, pattern, max_results)

    @tool(parse_docstring=True)
    def project_stats(path: str = ".") -> ToolResult:
        """统计项目或子模块的文本文件数、字节数、物理行数和语言分布，适合判断代码规模及主要语言。

        需要具体路径时使用 list_files 或 glob_files，需要类和方法清单时使用 extract_symbols。
        代码行数包含注释和空行，统计只覆盖成功读取的文本；检查 meta 中的跳过和截断信息。

        Args:
            path: 授权项目内的相对统计路径，默认 .，可指定子目录或单个文件。
        """
        return filesystem.project_stats(authorized_root, path)

    return _restrict_arguments([list_files, read_file, glob_files, grep_code, project_stats])


def create_ast_tools(root: str | Path) -> list[BaseTool]:
    """绑定 root 并创建三个 AST 工具，返回自动生成 Schema 的 LangChain 工具列表。"""
    authorized_root = project_root(root)

    @tool(parse_docstring=True)
    def parse_ast(path: str) -> ToolResult:
        """获取指定源码文件的详细语法树，适合分析复杂语法嵌套及节点父子关系。

        仅在确实需要详细语法结构时调用，完整节点表可能较大，避免频繁调用。
        快速理解文件结构优先使用 extract_symbols，已知目标结构时使用 query_ast。
        支持 Java、Python、JavaScript；通过 id 和 parent_id 表达层级，语法错误见 data.has_error 和 errors。

        Args:
            path: 授权项目内的相对源码路径，支持 .java、.py、.js、.jsx、.mjs、.cjs。
        """
        return ast.parse_ast(authorized_root, path)

    @tool(parse_docstring=True)
    def extract_symbols(path: str) -> ToolResult:
        """提取类、接口、方法、函数、参数、注解、导入及继承关系，快速理解源码文件结构时优先使用。

        返回符号所属作用域和行号，适合区分不同类中的同名方法。
        属性按语言语法提供，类型和继承名称保留源码表达。
        查看方法实现使用 read_file，查找特定语法结构使用 query_ast，复杂嵌套分析使用 parse_ast。

        Args:
            path: 授权项目内的相对源码路径，支持 .java、.py、.js、.jsx、.mjs、.cjs。
        """
        return ast.extract_symbols(authorized_root, path)

    @tool(parse_docstring=True)
    def query_ast(path: str, query: str) -> ToolResult:
        """通过标准 Tree-sitter Query 精准查询已知源码文件中的语法结构。

        query 必须使用 Query 语法，不能使用自然语言。例如 Java 查询所有方法为
        (method_declaration) @method，Python 查询函数为 (function_definition) @function。
        适合查询特定注解、继承、调用或条件语句，返回按匹配分组的捕获名称、源码片段和位置。
        节点类型随语言变化；了解文件整体结构优先使用 extract_symbols，关键词搜索使用 grep_code。
        行号从 1 开始，列号为从 0 开始的 UTF-8 字节列号，结束位置排除。

        Args:
            path: 授权项目内的相对源码路径，支持 .java、.py、.js、.jsx、.mjs、.cjs。
            query: 非空标准 Tree-sitter Query 表达式，使用 @名称 标记捕获，例如 (class_declaration) @class。
        """
        return ast.query_ast(authorized_root, path, query)

    return _restrict_arguments([parse_ast, extract_symbols, query_ast])


def create_lsp_tools(root: str | Path) -> list[BaseTool]:
    """绑定 root 并返回四个 Java 语义工具，注册时不启动语言服务器。"""
    authorized_root = project_root(root)

    @tool(parse_docstring=True)
    def find_definition(path: str, line: int, column: int) -> ToolResult:
        """根据 Java 源码中的符号位置查找定义，适合从调用点跨文件定位声明。

        先用 grep_code、read_file 或 query_ast 获取位置，语义定位交给 JDT LS。
        接口具体实现使用 find_implementation。结果行号从 1 开始，列号为 UTF-8 字节数。
        检查 meta 的分析局限和诊断数量，依赖缺失时结果可能不完整。

        Args:
            path: 授权项目内相对路径的 Java 源码文件。
            line: 符号所在行号，从 1 开始。
            column: 符号所在列，从 0 开始的 UTF-8 字节列号，与 AST 工具一致。
        """
        return lsp.find_definition(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def find_references(path: str, line: int, column: int) -> ToolResult:
        """查询指定 Java 符号在项目中的引用位置，适合追踪跨类使用关系。

        语义查询区分同名符号，结果排除声明位置。引用可能是调用、传递等多种用法。
        需要理解具体使用方式时，可用 read_file 或 query_ast 查看返回位置的上下文。

        Args:
            path: 授权项目内相对路径的 Java 源码文件。
            line: 符号所在行号，从 1 开始。
            column: 符号所在列，从 0 开始的 UTF-8 字节列号，结果也使用此规范。
        """
        return lsp.find_references(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def find_implementation(path: str, line: int, column: int) -> ToolResult:
        """查找 Java 接口、抽象方法或可重写方法的实现，适合继续追踪业务实现链路。

        从调用点查声明使用 find_definition，从接口声明查具体实现使用本工具。
        返回真实语言服务器位置，未找到时返回空列表并设置 meta.status。

        Args:
            path: 授权项目内相对路径的 Java 源码文件。
            line: 接口或方法符号所在行号，从 1 开始。
            column: 符号所在列，从 0 开始的 UTF-8 字节列号，结果也使用此规范。
        """
        return lsp.find_implementation(authorized_root, path, line, column)

    @tool(parse_docstring=True)
    def workspace_symbols(query: str) -> ToolResult:
        """按关键词搜索 JDT LS 已索引的 Java 类、接口和方法等符号，适合尚不知道符号文件位置时使用。

        文件名搜索使用 glob_files，源码关键词搜索使用 grep_code，单文件结构概览使用 extract_symbols。
        查询范围取决于项目导入及索引状态，结果包含可靠的名称、类型和位置。

        Args:
            query: 非空符号搜索关键词，例如 UserService，最多 2000 字符。
        """
        return lsp.workspace_symbols(authorized_root, query)

    return _restrict_arguments([find_definition, find_references, find_implementation, workspace_symbols])


def build_tools(root: str | Path) -> list[BaseTool]:
    """由宿主传入授权 root，返回可供 model.bind_tools 使用的十二个工具。"""
    return create_filesystem_tools(root) + create_ast_tools(root) + create_lsp_tools(root)
