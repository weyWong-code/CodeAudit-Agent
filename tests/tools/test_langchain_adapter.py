"""验证八个工具的自动 Schema、普通函数委托及授权根目录隔离。"""

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from tools import ast, filesystem, lsp
from tools.langchain_adapter import build_tools, create_ast_tools, create_filesystem_tools

CALLS = {
    "list_files": {"path": "."},
    "read_file": {"path": "Demo.java", "start_line": 1, "end_line": 1},
    "glob_files": {"pattern": "*.java"},
    "grep_code": {"query": "class", "pattern": "*.java"},
    "project_stats": {"path": "."},
    "parse_ast": {"path": "Demo.java"},
    "extract_symbols": {"path": "Demo.java"},
    "query_ast": {"path": "Demo.java", "query": "(class_declaration) @class"},
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """创建一个用于适配层测试的最小 Java 项目并返回根目录。"""
    root = tmp_path / "project"
    root.mkdir()
    (root / "Demo.java").write_text("class Demo {}\n", encoding="utf-8")
    return root


def test_generated_schemas_match_function_signatures(project: Path) -> None:
    """检查全部模型参数的名称、类型、描述、默认值及必填项与实际函数一致。"""
    registered = build_tools(project)
    assert [tool.name for tool in registered] == list(CALLS) + ["find_definition", "find_references", "find_implementation", "workspace_symbols"]
    for tool in registered:
        module = ast if hasattr(ast, tool.name) else filesystem
        if hasattr(lsp, tool.name):
            module = lsp
        original = getattr(module, tool.name)
        parameters = dict(inspect.signature(original).parameters)
        del parameters["root"]
        wrapper_parameters = dict(inspect.signature(tool.func).parameters)
        assert wrapper_parameters == parameters

        schema = tool.args_schema.model_json_schema()
        assert set(schema["properties"]) == set(parameters)
        assert schema["additionalProperties"] is False
        for name, parameter in parameters.items():
            definition = schema["properties"][name]
            assert definition["description"]
            if parameter.default is inspect.Parameter.empty:
                assert name in schema["required"]
            else:
                assert definition["default"] == parameter.default
                assert name not in schema.get("required", [])

        # 同时检查转换成模型函数调用格式后的 Schema，根目录只存在于闭包。
        model_schema = convert_to_openai_tool(tool)
        assert model_schema["function"]["description"]
        assert "root" not in model_schema["function"]["parameters"]["properties"]
        assert str(project) not in json.dumps(model_schema)


@pytest.mark.parametrize("name", CALLS)
def test_invoke_matches_plain_function(project: Path, name: str) -> None:
    """工具 invoke 的结果与同参数普通函数结果一致，包括统一响应格式。"""
    tools = {tool.name: tool for tool in build_tools(project)}
    module = ast if hasattr(ast, name) else filesystem
    expected = getattr(module, name)(project, **CALLS[name])
    assert expected["success"], expected
    assert tools[name].invoke(CALLS[name]) == expected


@pytest.mark.parametrize("name", CALLS)
def test_root_injection_is_rejected(project: Path, name: str) -> None:
    """额外的 root 参数会被 Schema 拒绝，模型无法替换宿主绑定的目录。"""
    tools = {tool.name: tool for tool in build_tools(project)}
    arguments: dict[str, Any] = dict(CALLS[name])
    arguments["root"] = str(project.parent)
    with pytest.raises(ValidationError) as error:
        tools[name].invoke(arguments)
    assert any(item["loc"] == ("root",) and item["type"] == "extra_forbidden" for item in error.value.errors())


@pytest.mark.parametrize("name", CALLS)
def test_path_escape_keeps_original_error(project: Path, name: str) -> None:
    """路径越界由原业务函数处理，适配层保留相同错误返回。"""
    tools = {tool.name: tool for tool in build_tools(project)}
    arguments = dict(CALLS[name])
    arguments["path"] = "../outside.java"
    result = tools[name].invoke(arguments)
    assert result["error"]["code"] == "PATH_OUTSIDE_ROOT"
    assert result["success"] is False


def test_separate_roots_and_existing_factory(project: Path, tmp_path: Path) -> None:
    """不同项目的工具各自绑定根目录，现有文件工具注册入口继续可用。"""
    other = tmp_path / "other"
    other.mkdir()
    (other / "Demo.java").write_text("class Other {}\n", encoding="utf-8")
    first = {tool.name: tool for tool in build_tools(project)}
    second = {tool.name: tool for tool in build_tools(other)}
    assert first["read_file"].invoke({"path": "Demo.java"})["data"]["lines"][0]["content"] == "class Demo {}"
    assert second["read_file"].invoke({"path": "Demo.java"})["data"]["lines"][0]["content"] == "class Other {}"
    assert len(create_filesystem_tools(project)) == 5
    assert len(create_ast_tools(project)) == 3


def test_business_errors_pass_through(project: Path) -> None:
    """合法类型的无效业务参数仍交由普通函数返回结构化错误。"""
    tools = {tool.name: tool for tool in build_tools(project)}
    result = tools["query_ast"].invoke({"path": "Demo.java", "query": "("})
    assert result["error"]["code"] == "INVALID_QUERY"
    result = tools["read_file"].invoke({"path": "Demo.java", "start_line": 0})
    assert result["error"]["code"] == "INVALID_ARGUMENT"
