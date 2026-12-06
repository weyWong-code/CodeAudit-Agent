# AST 工具
比如：
项目里有两个不同的类,刚好都有个叫 process 的方法，第一批工具都会搜出来，分不清
AST 工具就是用来解决这个局限的。抽象语法树


三个工具均为普通 Python 函数，返回 `success`、`data`、`error`、`meta`。调用代码中的根目录由调用方授权。源码读取复用文件工具的路径、链接、UTF-8 解码和单文件 2 MiB 限制。

## 文件职责

| 文件 | 职责 |
| --- | --- |
| `language_registry.py` | 后缀与 Language 对象映射，可添加新的语法包和后缀 |
| `parser.py` | 公共读取、解析、节点定位、源码截取及语法错误收集 |
| `parse_ast.py` | 将完整树转换为节点表，通过编号表达父子关系 |
| `extract_symbols.py` | 按语言提取符号、参数、注解、继承和导入 |
| `query_ast.py` | 编译并执行标准 Tree-sitter Query，按匹配分组返回捕获 |
| `__init__.py` | 导出三个公共函数 |

使用现有 Tree-sitter 0.27.0、tree-sitter-java 0.23.5、tree-sitter-python 0.25.0、tree-sitter-javascript 0.25.0。API 为 `Parser(Language)`、`Query(Language, expression)` 和 `QueryCursor(Query).matches(root_node)`。

## 调用方式

```python
from tools.ast import parse_ast, extract_symbols, query_ast

root = "examples/ast"
tree_result = parse_ast(root, "Example.java")
symbol_result = extract_symbols(root, "Example.java")
query_result = query_ast(root, "Example.java", "(class_declaration) @class")
```

三个结果的 `data` 都包含 `path`、`language`、`has_error`、`errors`。解析器可以恢复的源码错误仍返回成功，同时设置 `has_error` 并给出错误位置。错误位置用 `is_missing` 区分补入的缺失节点。文件访问、语言支持或 Query 编译失败返回结构化错误。

`parse_ast` 另外返回 `root_id` 和 `nodes`。每个节点包含 `node_type`、`start_line`、`end_line`、`id`、`parent_id`，节点角色存在时附带 `field_name`。数组下标等于节点编号，通过 parent_id 恢复父子关系。标点等匿名节点也保留，语法错误统一查看文件级 has_error 和 errors。精简的扁平节点表减少重复字段，同时完整表达嵌套关系。

`extract_symbols` 另外返回 `symbols`、`imports`，Java 文件有包声明时还返回 `package`。符号包含名称、类别、所属作用域、模块文件、源码位置和适用的附加字段。类型、继承和导入均保留源码表达。Java 重载方法分别返回，可能具有相同的 qualified_name，可以结合参数及位置区分。

`query_ast` 另外返回 `matches`。每项包含从 0 开始的 `pattern_index` 和 `captures`。每个捕获仅包含 `node_type`、`start_line`、`start_column`、`end_line`、`end_column`、`capture_name`、`text` 七个字段。字节偏移供内部源码截取和排序使用，同一次匹配的多个捕获放在一起。查询中需要用 `@名称` 标记要返回的节点。

## 位置规则

- 行号从 1 开始。
- 列号从 0 开始，以该行起点到节点位置的 UTF-8 字节数计数。一个中文字符通常占 3 个字节。
- `start_byte`、`end_byte` 是相对于去除 UTF-8 BOM 后源码的字节偏移。
- 起点包含、终点排除，源码片段为 `source[start_byte:end_byte]`。
- 公共读取函数保留原始换行符，CRLF 的两个字节计入字节偏移。

## Query 示例

继承 Base 的类。

```scheme
(class_declaration
  superclass: (superclass (type_identifier) @base)
  (#eq? @base "Base")) @class
```

包含 Audit 注解的方法。带参数和不带参数的注解分别对应 annotation 和 marker_annotation。

```scheme
(method_declaration
  (modifiers
    [(annotation name: (identifier) @annotation)
     (marker_annotation name: (identifier) @annotation)])
  (#eq? @annotation "Audit")) @method
```

调用 send 的语句。

```scheme
(method_invocation
  name: (identifier) @name
  (#eq? @name "send")) @call
```

查询条件和异常处理结构。

```scheme
(if_statement) @condition
(try_statement) @handling
```

## 支持范围

- Java 支持类、接口、枚举、record、注解类型、方法、构造方法、紧凑 record 构造方法、参数、返回类型、泛型声明、注解、导入、extends 和 implements，以及嵌套作用域。
- Python 支持类、函数、方法、参数与类型标注、返回类型、装饰器、导入和基类表达式。
- JavaScript 支持类、方法、构造方法、普通及生成器函数、箭头函数、参数、ES import 和 extends。支持 `.js`、`.jsx`、`.mjs`、`.cjs` 后缀。
- 提取结果来自单文件语法结构，类型和继承名称尚未进行跨文件符号解析。Python 动态导入和 JavaScript require 调用可通过 Query 查询。
- TypeScript 后缀暂未接入。Python lambda、变量及字段清单暂未单独作为符号输出，完整语法树和 Query 可用于查看这些节点。
- 公共返回函数对符号提取及 Query 输出保留 128000 字符上限，超限返回 `OUTPUT_LIMIT`，可缩小 Query 范围。`parse_ast` 完整返回节点表。
- 每次调用读取当前文件并解析，文件修改后会立即反映在结果中。

## 独立调试与测试

PyCharm 可以分别运行以下三个文件，并在对应工具内设置断点。

- `examples/ast/debug_parse_ast.py`
- `examples/ast/debug_extract_symbols.py`
- `examples/ast/debug_query_ast.py`

三个入口均以同目录 `Example.java` 为测试输入，输出完整 JSON。查询入口中可以直接修改 query 字符串。

```powershell
uv --cache-dir .uv-cache run --offline --frozen python -m pytest tests/tools/test_ast.py -q -o asyncio_default_fixture_loop_scope=function
```
