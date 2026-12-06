"""提取文件里的类、方法、参数、继承关系、注解和导入，整理成清单。 """
# 最实用的方法，只有不够用才去查找parser

import logging
from pathlib import Path
from typing import Any

from tree_sitter import Node

from tools.filesystem.common import ToolError, ToolResult, failure, success
from .parser import file_info, node_location, node_text, parse_source

logger = logging.getLogger(__name__)

JAVA_KINDS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "annotation",
    "method_declaration": "method",
    "annotation_type_element_declaration": "method",
    "constructor_declaration": "constructor",
    "compact_constructor_declaration": "constructor",
}
IMPORT_NODES = {"import_declaration", "import_statement", "import_from_statement"}


def annotations(node: Node, source: bytes) -> list[str]:
    """从 node 的 modifiers 或 Python 装饰器包装节点中返回注解源码列表。"""
    values = []
    for child in node.named_children:
        if child.type == "modifiers":
            for modifier in child.named_children:
                if modifier.type in {"annotation", "marker_annotation"}:
                    values.append(node_text(source, modifier))
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        for child in parent.named_children:
            if child.type == "decorator":
                values.append(node_text(source, child))
    return values


def java_parameters(container: Node | None, source: bytes) -> list[dict[str, Any]]:
    """从 Java 参数列表 container 返回参数名称、类型、注解、源码和位置。"""
    parameters = []
    if container is None:
        return parameters
    for node in container.named_children:
        if node.type not in {"formal_parameter", "spread_parameter", "receiver_parameter"}:
            continue
        item = node_location(node)
        item["text"] = node_text(source, node)
        name = node.child_by_field_name("name")
        type_node = node.child_by_field_name("type")
        if node.type == "receiver_parameter":
            item["name"] = "this"
            for child in node.named_children:
                if child.type not in {"modifiers", "annotation", "marker_annotation"}:
                    type_node = child
                    break
        # Java 可变参数的名字位于 variable_declarator，类型没有命名字段。
        if node.type == "spread_parameter":
            item["variadic"] = True
            for child in node.named_children:
                if child.type == "variable_declarator":
                    name = child.child_by_field_name("name")
                elif child.type != "modifiers" and type_node is None:
                    type_node = child
        if name is not None:
            item["name"] = node_text(source, name)
        if type_node is not None:
            item["type"] = node_text(source, type_node)
            dimensions = node.child_by_field_name("dimensions")
            if dimensions is not None:
                item["type"] += node_text(source, dimensions)
        values = annotations(node, source)
        if values:
            item["annotations"] = values
        parameters.append(item)
    return parameters


def script_parameters(container: Node | None, source: bytes) -> list[dict[str, Any]]:
    """从 Python 或 JavaScript 参数列表返回参数信息，解构参数保留 pattern。"""
    parameters = []
    if container is None:
        return parameters
    # JavaScript 单参数箭头函数可能没有括号，此时 container 就是参数本身。
    nodes = container.named_children
    if container.type == "identifier":
        nodes = [container]
    for node in nodes:
        if node.type == "comment":
            continue
        item = node_location(node)
        item["text"] = node_text(source, node)
        name = node.child_by_field_name("name")
        type_node = node.child_by_field_name("type")
        default = node.child_by_field_name("value")
        if node.type == "identifier":
            name = node
        elif node.type == "assignment_pattern":
            name = node.child_by_field_name("left")
            default = node.child_by_field_name("right")
        elif node.type in {"typed_parameter", "list_splat_pattern", "dictionary_splat_pattern", "rest_pattern"}:
            for child in node.named_children:
                if child.type != "type":
                    name = child
                    break
        if name is not None and name.type == "identifier":
            item["name"] = node_text(source, name)
        elif name is not None:
            item["pattern"] = node_text(source, name)
        else:
            item["pattern"] = node_text(source, node)
        if type_node is not None:
            item["type"] = node_text(source, type_node)
        if default is not None:
            item["default"] = node_text(source, default)
        parameters.append(item)
    return parameters


def java_relations(node: Node, source: bytes) -> dict[str, list[str]]:
    """从 Java 类或接口 node 返回 extends、implements 中的类型源码。"""
    relations: dict[str, list[str]] = {}
    for child in node.named_children:
        if child.type in {"superclass", "extends_interfaces"}:
            relation = "extends"
        elif child.type == "super_interfaces":
            relation = "implements"
        else:
            continue
        types = child.named_children
        if len(types) == 1 and types[0].type == "type_list":
            types = types[0].named_children
        values = []
        for type_node in types:
            values.append(node_text(source, type_node))
        relations[relation] = values
    return relations


def symbol_kind(node: Node, language: str, owner_kind: str) -> str | None:
    """根据 node 的语言和所在作用域返回符号类别，非目标节点返回 None。"""
    if language == "java":
        return JAVA_KINDS.get(node.type)
    if language == "python":
        if node.type == "class_definition":
            return "class"
        if node.type == "function_definition":
            if owner_kind == "class":
                return "method"
            return "function"
    if language == "javascript":
        if node.type in {"class_declaration", "class"}:
            return "class"
        if node.type == "method_definition":
            return "method"
        if node.type in {"function_declaration", "generator_function_declaration", "function_expression", "generator_function", "arrow_function"}:
            return "function"
    return None


def symbol_name(node: Node, source: bytes) -> str:
    """返回 node 的显式名称，或 JavaScript 绑定名称，匿名节点使用位置标识。"""
    name = node.child_by_field_name("name")
    if name is None and node.parent is not None:
        parent = node.parent
        if parent.type == "variable_declarator":
            name = parent.child_by_field_name("name")
        elif parent.type == "pair":
            name = parent.child_by_field_name("key")
        elif parent.type == "assignment_expression":
            name = parent.child_by_field_name("left")
    if name is not None:
        return node_text(source, name)
    return f"<anonymous@{node.start_point.row + 1}:{node.start_point.column}>"


def extract_symbols(root: str | Path, path: str) -> ToolResult:
    """读取 root 内的 path，返回符号、导入及语法错误；类型和关系保留源码表达。"""
    logger.info("执行 extract_symbols")
    try:
        relative_path, language, source, tree = parse_source(root, path)
        data = file_info(relative_path, language, tree)
        module = relative_path
        for child in tree.root_node.named_children:
            if child.type == "package_declaration" and child.named_children:
                module = node_text(source, child.named_children[-1])
                data["package"] = module
        symbols = []
        imports = []
        pending = [(tree.root_node, module, "module")]
        while pending:
            node, owner, owner_kind = pending.pop()
            child_owner = owner
            child_owner_kind = owner_kind
            if node.type in IMPORT_NODES:
                item = node_location(node)
                item["text"] = node_text(source, node)
                imports.append(item)
            kind = symbol_kind(node, language, owner_kind)
            if kind is not None:
                name = symbol_name(node, source)
                # JavaScript 的 constructor 只有位于类内部时才是构造方法。
                if language == "javascript" and kind == "method" and name == "constructor" and owner_kind == "class":
                    kind = "constructor"
                item = node_location(node)
                item.update({"name": name, "kind": kind, "owner": owner, "module": relative_path})
                item["qualified_name"] = owner + "." + name
                item["has_error"] = node.has_error
                values = annotations(node, source)
                if values:
                    key = "decorators" if language == "python" else "annotations"
                    item[key] = values
                parameters = node.child_by_field_name("parameters")
                if parameters is None:
                    parameters = node.child_by_field_name("parameter")
                if language == "java":
                    item.update(java_relations(node, source))
                    # 紧凑 record 构造方法沿用 record 头部的参数。
                    if node.type == "compact_constructor_declaration":
                        record = node.parent.parent
                        parameters = record.child_by_field_name("parameters")
                    if parameters is not None or kind in {"method", "constructor"}:
                        item["parameters"] = java_parameters(parameters, source)
                    return_type = node.child_by_field_name("type")
                    if kind == "method" and return_type is not None:
                        item["return_type"] = node_text(source, return_type)
                        dimensions = node.child_by_field_name("dimensions")
                        if dimensions is not None:
                            item["return_type"] += node_text(source, dimensions)
                    type_parameters = node.child_by_field_name("type_parameters")
                    if type_parameters is not None:
                        item["type_parameters"] = node_text(source, type_parameters)
                else:
                    if kind in {"function", "method", "constructor"}:
                        item["parameters"] = script_parameters(parameters, source)
                    return_type = node.child_by_field_name("return_type")
                    if return_type is not None:
                        item["return_type"] = node_text(source, return_type)
                    bases = node.child_by_field_name("superclasses")
                    if bases is not None:
                        item["bases"] = []
                        for base in bases.named_children:
                            item["bases"].append(node_text(source, base))
                    for child in node.named_children:
                        if child.type == "class_heritage":
                            item["extends"] = []
                            for base in child.named_children:
                                item["extends"].append(node_text(source, base))
                symbols.append(item)
                child_owner = item["qualified_name"]
                child_owner_kind = kind
            # 匿名类的成员使用独立作用域，避免被归入外层具名类。
            if language == "java" and node.type == "object_creation_expression":
                for child in node.named_children:
                    if child.type == "class_body":
                        child_owner = owner + f".<anonymous@{node.start_point.row + 1}>"
                        child_owner_kind = "class"
            for child in reversed(node.named_children):
                pending.append((child, child_owner, child_owner_kind))
        data["symbols"] = symbols
        data["imports"] = imports
        return success(data)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)

if __name__ == "__main__":
    import json

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    target_file = r"src\main\java\c83\Test.java"

    result = extract_symbols(root, target_file)
    print(json.dumps(result, ensure_ascii=False, indent=2))