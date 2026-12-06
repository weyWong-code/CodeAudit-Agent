"""LSP 协议、坐标转换、结果过滤、能力检查和根目录注入的单元测试。"""

import io
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from tools import lsp
from tools.filesystem.common import ToolError
from tools.langchain_adapter import create_lsp_tools
from tools.lsp.client import LspClient, read_message
from tools.lsp.server_manager import JavaServer, from_lsp_position, normalize_locations, server_settings, to_lsp_position


@pytest.fixture
def client():
    """启动协议测试进程，返回客户端，并在测试后释放线程及管道。"""
    script = Path(__file__).resolve().parents[1] / "fixtures" / "lsp_server.py"
    process = subprocess.Popen([sys.executable, "-I", "-S", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client = LspClient(process, "file:///project", {"java": {"autobuild": {"enabled": False}}})
    try:
        yield client
    finally:
        if process.poll() is None:
            client.notify("exit", {})
            process.wait(timeout=5)
        for thread in client.threads:
            thread.join(timeout=1)
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()


def test_protocol_requests_and_server_callbacks(client):
    """验证 UTF-8 字节长度、初始化、主动配置请求及只读编辑拒绝。"""
    result = client.request("initialize", {})
    client.capabilities = result["capabilities"]
    client.notify("initialized", {})
    client.wait_ready(timeout=2)
    assert client.supports("definitionProvider")
    assert not client.supports("implementationProvider")
    assert client.request("echo", {"text": "中文😀"}) == {"text": "中文😀"}
    assert client.request("config", {}) == [{"enabled": False}]
    assert client.request("edit", {})["applied"] is False
    with pytest.raises(ToolError, match="unsupported") as error:
        client.request("unsupported", {})
    assert error.value.code == "UNSUPPORTED_CAPABILITY"
    assert client.request("shutdown") is None


def test_out_of_order_responses(client):
    """两个并发请求的响应即使倒序到达，也按 ID 交给各自调用者。"""
    original = client.send
    first_sent = threading.Event()

    def send(message):
        """发送 first 后通知测试线程，避免依靠固定 sleep 安排顺序。"""
        original(message)
        if message.get("method") == "first":
            first_sent.set()

    client.send = send
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.request, "first", {}, 3)
        assert first_sent.wait(2)
        second = pool.submit(client.request, "second", {}, 3)
        assert second.result() == "second"
        assert first.result() == "first"


def test_timeouts_and_process_exit(client):
    """请求超时、项目未就绪和进程退出具有不同的明确错误码。"""
    with pytest.raises(ToolError) as error:
        client.wait_ready(timeout=0.01)
    assert error.value.code == "PROJECT_NOT_READY"
    with pytest.raises(ToolError) as error:
        client.request("never", timeout=0.05)
    assert error.value.code == "REQUEST_TIMEOUT"
    assert not client.pending
    with pytest.raises(ToolError) as error:
        client.request("crash", timeout=2)
    assert error.value.code == "SERVER_EXITED"


@pytest.mark.parametrize("frame", [b"Bad header\r\n\r\n", b"Content-Length: -1\r\n\r\n", b"Content-Length: 100\r\n\r\n{}"])
def test_invalid_frames(frame):
    """错误帧或未完整接收的正文应当报错。"""
    with pytest.raises((ToolError, EOFError)):
        read_message(io.BytesIO(frame))


@pytest.mark.parametrize("encoding,character", [("utf-16", 4), ("utf-8", 8), ("utf-32", 3)])
def test_position_conversion(encoding, character):
    """中文和补充平面字符在 UTF-8、UTF-16、UTF-32 之间往返转换。"""
    text = "a中😀z\r\nnext\n"
    position = to_lsp_position(text, 1, 8, encoding)
    assert position == {"line": 0, "character": character}
    assert from_lsp_position(text, position, encoding) == (1, 8)
    assert to_lsp_position(text, 3, 0, encoding) == {"line": 2, "character": 0}
    with pytest.raises(ToolError):
        to_lsp_position(text, 1, 2, encoding)


def test_location_formats_and_root_filter(tmp_path):
    """验证 Location、LocationLink、符号信息及外部 URI 过滤。"""
    root = tmp_path / "project"
    root.mkdir()
    path = root / "中文 文件.java"
    path.write_text("a中😀z", encoding="utf-8")
    server = SimpleNamespace(root=root, client=SimpleNamespace(encoding="utf-16", diagnostics={}))
    region = {"start": {"line": 0, "character": 1}, "end": {"line": 0, "character": 4}}
    response = [
        {"uri": path.as_uri(), "range": region},
        {"targetUri": path.as_uri(), "targetSelectionRange": region},
        {"name": "Demo", "kind": 5, "location": {"uri": path.as_uri(), "range": region}},
        {"uri": (tmp_path / "outside.java").as_uri(), "range": region},
        {"uri": "jdt://contents/example", "range": region},
    ]
    result = normalize_locations(server, response)
    assert len(result["data"]) == 2
    assert result["data"][0]["start_column"] == 1
    assert result["data"][0]["end_column"] == 8
    assert result["data"][1]["name"] == "Demo"
    assert result["meta"]["skipped_locations"] == 2
    assert normalize_locations(server, None)["meta"]["status"] == "not_found"
    assert normalize_locations(server, response[-1:])["meta"]["status"] == "filtered"


def test_document_sync():
    """首次打开、内容未变及内容改变时分别发送 didOpen、零通知和 didChange。"""
    messages = []
    client = SimpleNamespace(capabilities={"textDocumentSync": {"change": 2}}, encoding="utf-16", notify=lambda method, params: messages.append((method, params)))
    server = JavaServer.__new__(JavaServer)
    server.client = client
    server.documents = {}
    path = Path("Demo.java").resolve()
    server.sync_document(path, "a中😀z")
    server.sync_document(path, "a中😀z")
    server.sync_document(path, "changed")
    assert [method for method, _ in messages] == ["textDocument/didOpen", "textDocument/didChange"]
    assert messages[-1][1]["textDocument"]["version"] == 2
    assert messages[-1][1]["contentChanges"][0]["range"]["end"]["character"] == 5


def test_default_settings(tmp_path):
    """默认设置关闭自动构建和构建工具导入，避免执行项目构建脚本。"""
    settings = server_settings(tmp_path)["java"]
    assert settings["autobuild"]["enabled"] is False
    assert settings["import"]["maven"]["enabled"] is False
    assert settings["import"]["gradle"]["enabled"] is False
    assert settings["import"]["maven"]["offline"]["enabled"] is True


@pytest.mark.parametrize("name", ["find_definition", "find_references", "find_implementation", "workspace_symbols"])
def test_lsp_adapters(tmp_path, monkeypatch, name):
    """隔离语言服务器，验证适配层委托、root 隐藏及额外根目录拒绝。"""
    tools = {tool.name: tool for tool in create_lsp_tools(tmp_path)}
    arguments = {"query": "Demo"} if name == "workspace_symbols" else {"path": "Demo.java", "line": 1, "column": 6}
    calls = []

    def invoke(root, *args):
        """记录适配器的内部调用，仅用于单元测试。"""
        calls.append((root, args))
        return {"success": True, "data": [], "error": None, "meta": {}}

    monkeypatch.setattr(lsp, name, invoke)
    assert "root" not in tools[name].args
    assert tools[name].invoke(arguments)["success"]
    assert calls[0][0] == tmp_path.resolve()
    with pytest.raises(ValidationError):
        tools[name].invoke({**arguments, "root": str(tmp_path.parent)})


def test_invalid_inputs_do_not_start_server(tmp_path, monkeypatch):
    """无效后缀、越界位置和空查询在启动服务器之前返回错误。"""
    (tmp_path / "Demo.py").write_text("x = 1", encoding="utf-8")
    (tmp_path / "Demo.java").write_text("class Demo {}", encoding="utf-8")
    assert lsp.find_definition(tmp_path, "Demo.py", 1, 0)["error"]["code"] == "UNSUPPORTED_LANGUAGE"
    assert lsp.find_definition(tmp_path, "../Demo.java", 1, 0)["error"]["code"] == "PATH_OUTSIDE_ROOT"
    assert not lsp.find_definition(tmp_path, "Demo.java", 1, 999)["success"]
    assert lsp.workspace_symbols(tmp_path, "")["error"]["code"] == "INVALID_ARGUMENT"
