总体总结：Filesystem 负责读取代码，AST 负责理解代码结构，LSP 负责理解代码关系。

# LangChain 工具适配

`langchain_adapter.py` 使用 `@tool(parse_docstring=True)`，从包装函数的签名和中文 Args 说明自动生成 Tool Schema。每个包装函数将调用委托给已有的普通 Python 函数，返回 success、data、error、meta。

`build_tools(root)` 返回八个工具，依次为 list_files、read_file、glob_files、grep_code、project_stats、parse_ast、extract_symbols、query_ast。宿主传入的 root 在注册时规范化并保存在闭包中。模型参数只有实际业务参数，额外参数会触发 Schema 校验错误。

使用现有 langchain-core 1.8.5 和 Pydantic 依赖。

## 查看 Schema

```python
import json
from langchain_core.utils.function_calling import convert_to_openai_tool
from tools.langchain_adapter import build_tools

tools = build_tools("examples/ast")
for registered_tool in tools:
    print(registered_tool.name)
    print(json.dumps(registered_tool.args_schema.model_json_schema(), ensure_ascii=False, indent=2))
    print(json.dumps(convert_to_openai_tool(registered_tool), ensure_ascii=False, indent=2))
```

参数 Schema 包含类型、中文描述、默认值和必填项。`root` 只由外部程序配置，模型可见的 properties 中没有 root。

## 独立调用

```python
from tools.langchain_adapter import build_tools

tools = build_tools("examples/ast")
by_name = {registered_tool.name: registered_tool for registered_tool in tools}

print(by_name["list_files"].invoke({}))
print(by_name["read_file"].invoke({"path": "Example.java", "start_line": 1, "end_line": 10}))
print(by_name["glob_files"].invoke({"pattern": "*.java"}))
print(by_name["grep_code"].invoke({"query": "process", "pattern": "*.java"}))
print(by_name["project_stats"].invoke({}))
print(by_name["extract_symbols"].invoke({"path": "Example.java"}))
print(by_name["query_ast"].invoke({"path": "Example.java", "query": "(method_declaration) @method"}))
print(by_name["parse_ast"].invoke({"path": "Example.java"}))
```

后续已有模型实例时，可调用 `model.bind_tools(tools)` 绑定这些工具。

原有 `create_filesystem_tools(root)` 继续返回五个文件工具，`create_ast_tools(root)` 返回三个 AST 工具。直接调用业务函数仍使用各自模块的普通函数。

## 选择工具

| 需求 | 工具 |
| --- | --- |
| 查看完整目录结构 | list_files |
| 根据文件名或后缀定位文件 | glob_files |
| 根据关键词或正则定位代码行 | grep_code |
| 查看已知文件的具体实现或上下文 | read_file |
| 判断代码规模和主要语言 | project_stats |
| 快速理解文件中的类、方法和继承关系 | extract_symbols |
| 使用标准 Tree-sitter Query 查询指定语法结构 | query_ast |
| 需要详细语法嵌套和节点层级 | parse_ast |

`parse_ast` 会返回完整节点表，应在需要详细结构时调用。Query 的节点类型与语言有关，Java 可用 `(method_declaration) @method`，Python 可用 `(function_definition) @function`。

## 测试

```powershell
uv --cache-dir .uv-cache run --offline --frozen python -m pytest tests/tools/test_langchain_adapter.py -q -o asyncio_default_fixture_loop_scope=function
```

测试检查模型可见 Schema、参数与普通函数签名的一致性、八个工具的 invoke 结果、root 注入拒绝、越界错误和不同根目录之间的隔离。
