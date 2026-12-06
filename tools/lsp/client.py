"""通过进程标准输入输出交换 LSP 消息，处理 JSON-RPC 请求与响应。"""

import json
import logging
import queue
import subprocess
import threading
import time
from typing import Any, BinaryIO

from tools.filesystem.common import ToolError

logger = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 64 * 1024 * 1024


def read_message(stream: BinaryIO) -> dict[str, Any]:
    """从二进制 stream 读取 Content-Length 帧，完整读取正文后解码 JSON。"""
    headers = {}
    header_size = 0
    while True:
        line = stream.readline(16385)
        if not line:
            raise EOFError("语言服务器输出已关闭。")
        header_size += len(line)
        if header_size > 16384:
            raise ToolError("PROTOCOL_ERROR", "LSP 消息头过长。")
        if line in (b"\r\n", b"\n"):
            break
        name, separator, value = line.partition(b":")
        if not separator:
            raise ToolError("PROTOCOL_ERROR", "无效的 LSP 消息头。")
        headers[name.strip().lower()] = value.strip()
    try:
        size = int(headers[b"content-length"])
    except (KeyError, ValueError):
        raise ToolError("PROTOCOL_ERROR", "LSP Content-Length 缺失或无效。") from None
    if not 0 < size <= MAX_MESSAGE_BYTES:
        raise ToolError("PROTOCOL_ERROR", "LSP 消息长度超出允许范围。")
    parts = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("LSP 消息正文尚未接收完整，进程已退出。")
        parts.append(chunk)
        remaining -= len(chunk)
    body = b"".join(parts)
    text = body.decode("utf-8")
    message = json.loads(text)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ToolError("PROTOCOL_ERROR", "响应不是 JSON-RPC 2.0 对象。")
    return message


class LspClient:
    """一个进程对应一个客户端，接收线程分发响应，调用线程等待自己的请求。"""

    def __init__(self, process: subprocess.Popen, root_uri: str, settings: dict[str, Any]) -> None:
        """绑定 process、授权根 URI 和设置，并启动 stdout、stderr 接收线程。"""
        self.process = process
        self.root_uri = root_uri
        self.settings = settings
        self.capabilities: dict[str, Any] = {}
        self.encoding = "utf-16"
        self.pending: dict[int, queue.Queue] = {}
        self.next_id = 0
        self.state_lock = threading.RLock()
        self.write_lock = threading.Lock()
        self.condition = threading.Condition(self.state_lock)
        self.started = False
        self.progress: set[str | int] = set()
        self.failure: ToolError | None = None
        self.diagnostics: dict[str, int] = {}
        self.threads = [
            threading.Thread(target=self._read_loop, daemon=True),
            threading.Thread(target=self._stderr_loop, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def send(self, message: dict[str, Any]) -> None:
        """将 message 编码为 UTF-8 帧并写入 stdin，写锁防止并发消息交错。"""
        text = json.dumps(message, ensure_ascii=False)
        body = text.encode("utf-8")
        # Content-Length 按 UTF-8 字节计数，不能使用字符串字符数。
        header = f"Content-Length: {len(body)}\r\n\r\n"
        frame = header.encode("ascii") + body
        try:
            with self.write_lock:
                if self.process.poll() is not None:
                    raise ToolError("SERVER_EXITED", "语言服务器进程已经退出。")
                self.process.stdin.write(frame)
                self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise ToolError("SERVER_EXITED", f"向语言服务器发送消息失败，{error}") from error

    def notify(self, method: str, params: dict[str, Any]) -> None:
        """发送无需响应的 method 通知，params 是协议参数。"""
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: Any = None, timeout: float = 30) -> Any:
        """发送 method 和 params，最多等待 timeout 秒；返回 result，失败时抛出 ToolError。"""
        with self.state_lock:
            if self.failure:
                raise self.failure
            self.next_id += 1
            request_id = self.next_id
            response_queue = queue.Queue()
            self.pending[request_id] = response_queue
        message = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }
        try:
            # 先登记队列再发送，接收线程才能接住立即到达的响应。
            self.send(message)
            try:
                response = response_queue.get(timeout=timeout)
            except queue.Empty:
                try:
                    self.notify("$/cancelRequest", {"id": request_id})
                except ToolError:
                    # 取消失败不能覆盖原来的超时错误。
                    pass
                raise ToolError("REQUEST_TIMEOUT", f"LSP 请求 {method} 超时。") from None
            if isinstance(response, ToolError):
                raise response
            if "error" in response:
                error = response["error"]
                server_code = error.get("code")
                if server_code == -32601:
                    code = "UNSUPPORTED_CAPABILITY"
                elif server_code == -32002:
                    code = "PROJECT_NOT_READY"
                else:
                    code = "LSP_QUERY_FAILED"
                message = str(error.get("message", "语言服务器请求失败。"))
                raise ToolError(code, message[:600])
            return response.get("result")
        finally:
            with self.state_lock:
                self.pending.pop(request_id, None)

    def _read_loop(self) -> None:
        """持续读取 stdout，根据 ID、method 区分响应、请求和通知。"""
        try:
            while True:
                message = read_message(self.process.stdout)
                if "method" in message:
                    if "id" in message:
                        self._server_request(message)
                    else:
                        self._notification(message)
                else:
                    with self.state_lock:
                        request_id = message.get("id")
                        target = self.pending.get(request_id)
                    if target is not None:
                        target.put(message)
        except (OSError, EOFError, ValueError, TypeError, ToolError) as error:
            if isinstance(error, ToolError):
                failure = error
            else:
                failure = ToolError("SERVER_EXITED", str(error)[:600])
            with self.condition:
                self.failure = failure
                for target in self.pending.values():
                    target.put(failure)
                self.condition.notify_all()

    def _stderr_loop(self) -> None:
        """单独消费 stderr，避免进程因错误日志管道填满而阻塞。"""
        try:
            for line in self.process.stderr:
                text = line.decode("utf-8", errors="replace")
                text = text.rstrip()
                logger.debug("JDT LS stderr %s", text[:1000])
        except (OSError, ValueError):
            return

    def _server_request(self, message: dict[str, Any]) -> None:
        """回复服务器主动请求，仅提供配置等只读能力，拒绝文件编辑和未知操作。"""
        method = message["method"]
        params = message.get("params") or {}
        response = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "workspace/configuration":
            values = []
            for item in params.get("items", []):
                value = self.settings
                section = item.get("section", "")
                for part in section.split("."):
                    if part:
                        if isinstance(value, dict):
                            value = value.get(part)
                        else:
                            value = None
                values.append(value)
            response["result"] = values
        elif method == "workspace/workspaceFolders":
            response["result"] = [{"uri": self.root_uri, "name": "audit-project"}]
        elif method in {"window/workDoneProgress/create", "window/showMessageRequest"}:
            response["result"] = None
        elif method == "workspace/applyEdit":
            response["result"] = {"applied": False, "failureReason": "只读代码审计客户端。"}
        else:
            response["error"] = {"code": -32601, "message": "客户端未提供此能力。"}
        self.send(response)

    def _notification(self, message: dict[str, Any]) -> None:
        """处理初始化状态、进度及诊断通知，唤醒等待索引就绪的调用方。"""
        method = message["method"]
        params = message.get("params") or {}
        with self.condition:
            if method == "language/status":
                if params.get("type") == "Started":
                    self.started = True
                elif params.get("type") == "Error":
                    error_message = str(params.get("message", "项目初始化失败。"))
                    self.failure = ToolError("PROJECT_NOT_READY", error_message[:600])
            elif method == "$/progress":
                token = params.get("token")
                progress = params.get("value", {})
                kind = progress.get("kind")
                if kind == "begin":
                    self.progress.add(token)
                elif kind == "end":
                    self.progress.discard(token)
            elif method == "textDocument/publishDiagnostics":
                # 只统计错误级诊断，避免把完整诊断内容放进工具结果。
                error_count = 0
                for item in params.get("diagnostics", []):
                    if item.get("severity") == 1:
                        error_count += 1
                uri = params.get("uri", "")
                self.diagnostics[uri] = error_count
            elif method in {"window/logMessage", "window/showMessage"}:
                logger.debug("JDT LS %s", str(params.get("message", ""))[:1000])
            self.condition.notify_all()

    def wait_ready(self, timeout: float = 120) -> None:
        """最多等待 timeout 秒，直到 Started 且当前进度结束；无返回值，失败时抛出异常。"""
        deadline = time.monotonic() + timeout
        with self.condition:
            while not self.started or self.progress:
                if self.failure:
                    raise self.failure
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolError("PROJECT_NOT_READY", "项目初始化或索引尚未就绪，请稍后重试。")
                self.condition.wait(remaining)

    def supports(self, capability: str) -> bool:
        """检查 capability 是否由 initialize 响应声明，包括空对象形式的能力选项。"""
        value = self.capabilities.get(capability)
        return value is True or isinstance(value, dict)

if __name__ == "__main__":
    from pathlib import Path
    from tools.lsp.server_manager import (
        get_server,
        close_servers,
    )

    logging.basicConfig(level=logging.INFO)

    # 被审计的 Java 项目
    root = Path(
        r"D:\utils\agent\deepagents-full-test\C83-api-java"
    ).resolve()

    # 需要分析的源码文件
    path = root / "src/main/java/c83/Test.java"

    try:
        # 1. 启动语言服务器，完成 initialize 初始化
        server = get_server(root)
        client = server.client

        print("语言服务器 PID：", server.process.pid)
        print("初始化成功")

        # 2. 查看语言服务器支持的能力
        print("服务器能力：")
        print(json.dumps(
            client.capabilities,
            ensure_ascii=False,
            indent=2
        ))

        # 3. 等待项目索引就绪
        client.wait_ready()
        print("项目索引已就绪")

        # 4. 读取并同步源码
        text = path.read_text(encoding="utf-8-sig")
        server.sync_document(path, text)
        print("源码同步完成")

        # 5. 构造查询参数
        params = {
            "textDocument": {"uri": path.as_uri()},
            "position": {"line": 14, "character": 8}
        }

        result = client.request("textDocument/definition", params)
        print(result)

        print("请求参数：")
        print(json.dumps(params, ensure_ascii=False, indent=2))

        # 6. 发送请求，查询 addUser 方法的引用
        result = client.request(
            "textDocument/references",
            params
        )

        # 7. 打印语言服务器返回的原始查询结果
        print("查询结果：")
        print(json.dumps(result, ensure_ascii=False, indent=2))

    finally:
        # 8. 关闭语言服务器
        close_servers()
        print("语言服务器已关闭")
