# 文件工具

五个工具是普通 Python 函数，共享代码集中在 `common.py`。`tools/langchain_adapter.py` 负责 LangChain 适配。文件工具仅使用 Python 标准库，搜索优先调用本机 `rg`，降级搜索直接在当前进程使用 `re`。适配层复用项目已有的 `langchain-core`，测试复用 `pytest`。

## 输入和输出

所有函数的首个参数 `root` 是宿主授权的项目根目录。返回结构包含 `success`、`data`、`error` 和 `meta`。成功时 `error` 为 `None`，失败时 `data` 为 `None`，错误包含 `code` 和 `message`。`meta.truncated` 表示达到深度、遍历、读取或输出限制，`meta.skipped` 按原因记录跳过的文件数量。

| 函数 | 主要输入及默认值 | data 内容 |
| --- | --- | --- |
| `list_files` | `path="."` | 完整条目列表，每项包含相对路径、类型、深度 |
| `read_file` | `path`、`start_line=1`、`end_line=None`、`max_bytes=1048576`、`max_chars=50000` | 相对路径、带行号的 lines、文件总行数 |
| `glob_files` | `pattern`、`path="."`、`max_results=200` | 匹配文本文件的相对路径列表 |
| `grep_code` | `query`、`path="."`、`regex=False`、`case_sensitive=True`、`pattern="*"`、`max_results=100` | 匹配行列表，每项包含路径、行号、content、content_truncated |
| `project_stats` | `path="."` | file_count、total_lines、code_lines、total_bytes、languages |

行号从 1 开始，读取区间包含起止两端。行号超过文件末尾时返回空列表。目录直接子项深度为 1。文件查找和搜索工具的 Glob 使用 `/` 分隔路径，无斜杠的模式匹配任意层级文件名，有斜杠的模式相对项目根目录匹配。

`list_files(root, path=".")` 完整遍历指定目录，包含隐藏目录、依赖目录、二进制文件及特殊条目，只访问目录元数据。条目类型为 file、directory、symlink、junction 或 other。符号链接和 junction 会展示其自身，遍历在链接处停止，避免循环或访问授权目录外部。`depth` 只表达层级。结果按路径排序，`meta` 只包含 `total_entries`。目录访问失败时返回明确错误。

## 普通函数调用

在 PyCharm 中直接运行项目根目录的 `debug_tools.py`，可以通过菜单连续选择五个工具。启动时输入项目根目录，选定工具后输入 JSON 参数，直接回车使用示例参数。JSON 中提供的字段会覆盖示例值。输入 `r` 切换项目，输入 `0` 退出。在入口的工具调用处或具体工具内部设置断点即可调试。

在项目根目录运行以下代码。

```python
from tools.filesystem import (
    list_files, read_file, glob_files, grep_code, project_stats,
)

root = "."

print(list_files(root))  # 默认完整列出项目目录
print(list_files(root, path="agents"))  # 查看指定子目录
print(read_file(root, "agents/analyzer_agent.py", start_line=1, end_line=12))
print(glob_files(root, "agents/*_agent.py"))
print(grep_code(root, r"class\s+\w+Agent", regex=True, pattern="*.py"))
print(project_stats(root, path="agents"))
```

## LangChain 调用

```python
from tools.langchain_adapter import create_filesystem_tools

# 根目录在创建工具时绑定，模型参数中没有 root。
tools = create_filesystem_tools(".")
read_tool = next(tool for tool in tools if tool.name == "read_file")
result = read_tool.invoke({"path": "main.py", "start_line": 1, "end_line": 10})
print(result)
```

## 限制及统计口径

- 内容读取支持 UTF-8 及 UTF-8 BOM。二进制按 NUL、控制字节和解码结果识别。无有效 UTF-8 编码的文件会跳过并记录原因，直接读取则返回错误。`list_files` 展示所有类型和编码的文件名。
- 文件查找、读取、搜索和统计默认忽略 `.git`、`.idea`、`.venv`、`venv`、`node_modules`、`target`、`build`、`dist`、`__pycache__`、`.pytest_cache`、`.uv-cache`。`list_files` 展示这些目录及其内容。
- 路径必须位于授权根目录内。拒绝 `..`，符号链接和 Windows junction 仅供目录列表展示。普通函数由可信调用方提供 root，文件内容只作为数据处理。
- `list_files` 完整收集所有层级和条目并返回，内存占用随目录规模增长，可以通过 path 指定子目录。
- 内容读取工具的单文件上限为 2 MiB，`read_file` 默认上限为 1 MiB。`glob_files`、`grep_code`、`project_stats` 累计读取预算为 16 MiB，遍历上限为 10000 个条目，递归深度上限为 100。
- `glob_files` 和 `grep_code` 结果最多 500 项。`read_file` 最多返回 1000 行和 50000 个文本字符。搜索每行最多返回 1000 字符，并限制累计输出。这些工具最终 JSON 超过 128000 字符时返回 `OUTPUT_LIMIT`。
- 执行时长由调用方管理，耗时的正则搜索会持续执行到结束。
- ripgrep 通过标准输入读取已检查的文本快照，不自行访问项目文件。缺少 ripgrep 或其拒绝正则时使用 Python re 降级，实际引擎见 `meta.backend`。正则按行搜索，两种引擎的高级语法和 Unicode 语义可能不同，建议使用共同支持的表达式。
- 统计以成功读取的文本为准，文件数及字节数不含被跳过的二进制、超大或不可读文件。语言按扩展名分类，Other 包含文档和未知类型。code_lines 为已识别语言文件的物理行数，包含空行和注释。结果截断时，统计是部分结果。
- 路径校验适用于稳定的本地项目目录。对其他进程同时替换路径的竞争条件尚未提供操作系统级隔离保证。

## 执行测试

```powershell
uv --cache-dir .uv-cache run --offline --frozen python -m pytest tests/tools/test_filesystem.py -q -o asyncio_default_fixture_loop_scope=function
```

测试覆盖行范围、中文和 BOM、递归深度、Glob、忽略目录、二进制、根目录逃逸、符号链接或 Windows junction、读取预算、结果截断、两种搜索后端、无效正则、统计口径、LangChain 调用和文件内容只读检查。
