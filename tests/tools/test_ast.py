"""AST 工具单元测试，Java 为主，并验证 Python 和 JavaScript。"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from tools.ast import extract_symbols, parse_ast, query_ast
from tools.ast.parser import parse_source, walk_nodes
from tools.filesystem.common import ToolResult

JAVA_ROOT = Path(__file__).resolve().parents[2] / "examples" / "ast"
TOOLS = [(parse_ast, {}), (extract_symbols, {}), (query_ast, {"query": "(identifier) @name"})]


def test_parse_java_tree() -> None:
    """解析 Java 案例，确认完整节点、父子关系和位置可序列化。"""
    result = parse_ast(JAVA_ROOT, "Example.java")
    assert result["success"], result
    data = result["data"]
    assert data["language"] == "java"
    assert not data["has_error"]
    nodes = data["nodes"]
    assert nodes[0]["parent_id"] is None
    assert nodes[0]["node_type"] == "program"
    assert any(node["node_type"] == "class_declaration" for node in nodes)
    # 与原生节点逐项对照，确认精简字段没有过滤匿名节点或改变遍历顺序。
    _, _, _, tree = parse_source(JAVA_ROOT, "Example.java")
    original_nodes = list(walk_nodes(tree.root_node))
    assert len(nodes) == len(original_nodes)
    assert any(not node.is_named for node in original_nodes)
    original_ids = {}
    field_names = {}
    for index, original in enumerate(original_nodes):
        original_ids[original.id] = index
        for child_index, child in enumerate(original.children):
            field_names[child.id] = original.field_name_for_child(child_index)
    for index, node in enumerate(nodes):
        original = original_nodes[index]
        expected_fields = {"node_type", "start_line", "end_line", "id", "parent_id"}
        field_name = field_names.get(original.id)
        if field_name is not None:
            expected_fields.add("field_name")
            assert node["field_name"] == field_name
        assert set(node) == expected_fields
        assert node["id"] == index
        assert node["node_type"] == original.type
        assert node["start_line"] == original.start_point.row + 1
        assert node["end_line"] == original.end_point.row + 1
        if original.parent is not None:
            assert node["parent_id"] == original_ids[original.parent.id]
    json.dumps(result)


def test_extract_java_symbols() -> None:
    """验证类、接口、构造方法、参数、注解、导入及继承关系。"""
    result = extract_symbols(JAVA_ROOT, "Example.java")
    assert result["success"], result
    data = result["data"]
    symbols = {item["qualified_name"]: item for item in data["symbols"]}
    service = symbols["demo.OrderService"]
    assert service["extends"] == ["Base"]
    assert service["implements"] == ["Named"]
    assert service["annotations"] == ['@Audit("订单")']
    assert symbols["demo.Named"]["extends"] == ["Runnable"]
    assert symbols["demo.Named"]["kind"] == "interface"
    method = symbols["demo.OrderService.process"]
    assert method["owner"] == "demo.OrderService"
    assert method["return_type"] == "String"
    assert method["parameters"][0]["name"] == "text"
    assert method["parameters"][0]["type"] == "String"
    assert method["parameters"][0]["annotations"] == ['@Audit("参数")']
    assert method["parameters"][1]["name"] == "counts"
    assert method["parameters"][1]["type"] == "int"
    assert method["parameters"][1]["variadic"]
    assert symbols["demo.OrderService.Nested.process"]["owner"] == "demo.OrderService.Nested"
    constructor = symbols["demo.OrderService.OrderService"]
    assert constructor["kind"] == "constructor"
    assert "return_type" not in constructor
    assert symbols["demo.Result.Result"]["parameters"][0]["name"] == "value"
    assert symbols["demo.Status"]["kind"] == "enum"
    assert symbols["demo.Audit"]["kind"] == "annotation"
    assert len(data["imports"]) == 2
    assert "import static" in data["imports"][1]["text"]
    json.dumps(result)


@pytest.mark.parametrize("expression,node_type", [
    ("(class_declaration) @class", "class_declaration"),
    ('(class_declaration superclass: (superclass (type_identifier) @base) (#eq? @base "Base")) @class', "class_declaration"),
    ('(method_declaration (modifiers (annotation name: (identifier) @annotation)) (#eq? @annotation "Audit")) @method', "method_declaration"),
    ('(method_invocation name: (identifier) @name (#eq? @name "send")) @call', "method_invocation"),
    ("(if_statement) @condition", "if_statement"),
    ("(try_statement) @handling", "try_statement"),
])
def test_query_java(expression: str, node_type: str) -> None:
    """分别验证类、继承、注解、调用、条件和异常处理的标准 Query。"""
    result = query_ast(JAVA_ROOT, "Example.java", expression)
    assert result["success"], result
    captures = []
    for match in result["data"]["matches"]:
        captures.extend(match["captures"])
    assert any(capture["node_type"] == node_type for capture in captures)
    assert all(capture["capture_name"] and capture["text"] for capture in captures)
    for capture in captures:
        assert set(capture) == {
            "node_type", "start_line", "start_column", "end_line", "end_column",
            "capture_name", "text",
        }
    json.dumps(result)


def test_python_symbols(tmp_path: Path) -> None:
    """验证 Python 装饰器、类型标注、继承和嵌套函数作用域。"""
    source = 'import os\nfrom typing import List\n@tag\nclass Service(Base):\n    @staticmethod\n    def process(value: int = 1, *args, **kwargs) -> str:\n        def inner():\n            return "中文"\n        return inner()\n'
    (tmp_path / "sample.py").write_text(source, encoding="utf-8")
    result = extract_symbols(tmp_path, "sample.py")
    assert result["success"], result
    symbols = {item["name"]: item for item in result["data"]["symbols"]}
    assert symbols["Service"]["bases"] == ["Base"]
    assert symbols["Service"]["decorators"] == ["@tag"]
    assert symbols["process"]["decorators"] == ["@staticmethod"]
    assert symbols["process"]["parameters"][0]["type"] == "int"
    assert symbols["process"]["return_type"] == "str"
    assert symbols["inner"]["kind"] == "function"
    assert symbols["inner"]["owner"].endswith("Service.process")
    assert len(result["data"]["imports"]) == 2
    assert parse_ast(tmp_path, "sample.py")["data"]["language"] == "python"
    assert query_ast(tmp_path, "sample.py", "(function_definition) @fn")["data"]["matches"]


def test_javascript_symbols(tmp_path: Path) -> None:
    """验证 JavaScript 类、构造方法、继承、函数和箭头函数。"""
    source = 'import X from "x"; class Service extends Base { constructor(x) {} process(value = 1, ...args) {} } const arrow = x => x; function regular({name}) {}'
    (tmp_path / "sample.js").write_text(source, encoding="utf-8")
    result = extract_symbols(tmp_path, "sample.js")
    assert result["success"], result
    symbols = {item["name"]: item for item in result["data"]["symbols"]}
    assert symbols["Service"]["extends"] == ["Base"]
    assert symbols["constructor"]["kind"] == "constructor"
    assert symbols["arrow"]["parameters"][0]["name"] == "x"
    assert symbols["process"]["parameters"][0]["default"] == "1"
    assert "return_type" not in symbols["regular"]
    assert result["data"]["imports"]
    assert not parse_ast(tmp_path, "sample.js")["data"]["has_error"]
    assert query_ast(tmp_path, "sample.js", "(arrow_function) @fn")["data"]["matches"]


@pytest.mark.parametrize("tool,arguments", TOOLS)
def test_empty_and_broken_source(tmp_path: Path, tool: Callable[..., ToolResult], arguments: dict[str, Any]) -> None:
    """空文件正常解析，损坏源码返回部分结果和错误位置。"""
    file = tmp_path / "sample.java"
    file.write_text("", encoding="utf-8")
    result = tool(tmp_path, file.name, **arguments)
    assert result["success"] and not result["data"]["has_error"]
    file.write_text("class Good {} class Broken { void bad( }", encoding="utf-8")
    result = tool(tmp_path, file.name, **arguments)
    assert result["success"], result
    assert result["data"]["has_error"] and result["data"]["errors"]
    if tool is parse_ast:
        assert any(node["node_type"] == "class_declaration" for node in result["data"]["nodes"])
    else:
        assert "Good" in json.dumps(result)


def test_chinese_positions_and_bom(tmp_path: Path) -> None:
    """中文列号按 UTF-8 字节计数，BOM 被公共读取函数去掉。"""
    source = 'class 中文 { String 名称; }'
    (tmp_path / "sample.java").write_text(source, encoding="utf-8-sig")
    result = query_ast(tmp_path, "sample.java", "(identifier) @name")
    assert result["success"], result
    for match in result["data"]["matches"]:
        for capture in match["captures"]:
            # 此案例只有一行，UTF-8 字节列号可直接用于截取该行源码。
            expected = source.encode()[capture["start_column"]:capture["end_column"]].decode()
            assert expected == capture["text"]
            assert "start_byte" not in capture and "end_byte" not in capture
            assert capture["start_line"] == 1


def test_query_capture_sorting_and_groups(tmp_path: Path) -> None:
    """验证多模式分组以及同位置多捕获排序，精简字段后仍保留配对关系。"""
    (tmp_path / "Demo.java").write_text("class Demo { void run() {} }", encoding="utf-8")
    expression = """
    (method_declaration name: (identifier) @z @a) @method
    (class_declaration name: (identifier) @class_name) @class
    """
    result = query_ast(tmp_path, "Demo.java", expression)
    assert result["success"], result
    matches = result["data"]["matches"]
    assert len(matches) == 2
    groups = {match["pattern_index"]: match["captures"] for match in matches}
    assert [capture["capture_name"] for capture in groups[0]] == ["method", "a", "z"]
    assert [capture["text"] for capture in groups[0]] == ["void run() {}", "run", "run"]
    assert [capture["capture_name"] for capture in groups[1]] == ["class", "class_name"]
    assert groups[1][1]["text"] == "Demo"


@pytest.mark.parametrize("tool,arguments", TOOLS)
def test_input_errors(tmp_path: Path, tool: Callable[..., ToolResult], arguments: dict[str, Any]) -> None:
    """校验不存在、越界、不支持语言和二进制文件的结构化错误。"""
    assert not tool(tmp_path, "missing.java", **arguments)["success"]
    assert tool(tmp_path, "../outside.java", **arguments)["error"]["code"] == "PATH_OUTSIDE_ROOT"
    (tmp_path / "sample.txt").write_text("plain text", encoding="utf-8")
    assert tool(tmp_path, "sample.txt", **arguments)["error"]["code"] == "UNSUPPORTED_LANGUAGE"
    (tmp_path / "sample.java").write_bytes(b"\x00\xff")
    assert tool(tmp_path, "sample.java", **arguments)["error"]["code"] == "BINARY_FILE"
    (tmp_path / "sample.java").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    assert tool(tmp_path, "sample.java", **arguments)["error"]["code"] == "FILE_TOO_LARGE"


@pytest.mark.parametrize("expression", ["", "(", "(unknown_node) @x", "(class_declaration bad_field: (identifier)) @x"])
def test_invalid_query(expression: str) -> None:
    """非法 Query 返回 INVALID_QUERY，正常无匹配查询返回空数组。"""
    result = query_ast(JAVA_ROOT, "Example.java", expression)
    assert result["error"]["code"] == "INVALID_QUERY"
    result = query_ast(JAVA_ROOT, "Example.java", '((identifier) @name (#eq? @name "no_such_name"))')
    assert result["success"] and result["data"]["matches"] == []


def test_java_overloads_arrays_and_receiver(tmp_path: Path) -> None:
    """同名重载保留为独立符号，数组、泛型和 receiver 参数保留类型。"""
    source = "class A<T> { <R> R[] f(String names[], int... values) { return null; } void f(int x) {} void g(A<T> this) {} }"
    (tmp_path / "A.java").write_text(source, encoding="utf-8")
    result = extract_symbols(tmp_path, "A.java")
    assert result["success"], result
    methods = [item for item in result["data"]["symbols"] if item["name"] == "f"]
    assert len(methods) == 2
    assert methods[0]["return_type"] == "R[]"
    assert methods[0]["parameters"][0]["type"] == "String[]"
    assert methods[0]["type_parameters"] == "<R>"
    receiver = result["data"]["symbols"][-1]["parameters"][0]
    assert receiver["name"] == "this" and receiver["type"] == "A<T>"


def test_source_is_never_executed(tmp_path: Path) -> None:
    """源码中的文件写入语句仅被解析，三种工具均保持源码字节不变。"""
    marker = tmp_path / "executed.txt"
    source = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
    file = tmp_path / "sample.py"
    file.write_text(source, encoding="utf-8")
    before = file.read_bytes()
    for tool, arguments in TOOLS:
        assert tool(tmp_path, file.name, **arguments)["success"]
    assert not marker.exists()
    assert file.read_bytes() == before


def test_ast_rejects_link_escape(tmp_path: Path) -> None:
    """三个工具均复用路径检查，拒绝链接到授权根目录外的文件。"""
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "A.java").write_text("class A {}", encoding="utf-8")
    link = root / "linked"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        for tool, arguments in TOOLS:
            result = tool(root, "linked/A.java", **arguments)
            assert result["error"]["code"] == "SYMLINK_NOT_ALLOWED"
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
