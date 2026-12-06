"""单元测试专用协议进程，返回固定协议数据，不用于真实代码分析。"""

import json
import sys


def read():
    """读取客户端的一个完整 JSON-RPC 消息，EOF 返回 None。"""
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line == b"\r\n":
            break
        name, _, value = line.partition(b":")
        headers[name.lower()] = value.strip()
    return json.loads(sys.stdin.buffer.read(int(headers[b"content-length"])))


def send(message):
    """分段写入 UTF-8 帧，模拟管道正文被拆分的情况。"""
    body = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode()
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode())
    sys.stdout.buffer.flush()
    for index in range(0, len(body), 7):
        sys.stdout.buffer.write(body[index:index + 7])
        sys.stdout.buffer.flush()


def main():
    """响应测试方法，并覆盖乱序响应、主动请求、通知与进程退出。"""
    waiting = None
    for message in iter(read, None):
        method = message.get("method")
        if method == "exit":
            return
        if method == "initialized":
            send({"method": "language/status", "params": {"type": "Started"}})
        elif method == "initialize":
            send({"id": message["id"], "result": {"capabilities": {"definitionProvider": True}}})
        elif method == "first":
            waiting = message["id"]
        elif method == "second":
            send({"id": message["id"], "result": "second"})
            send({"id": waiting, "result": "first"})
        elif method == "never":
            continue
        elif method == "crash":
            return
        elif method in {"config", "edit"}:
            server_method = "workspace/configuration" if method == "config" else "workspace/applyEdit"
            send({"id": "server-request", "method": server_method, "params": {"items": [{"section": "java.autobuild"}]}})
            response = read()
            send({"id": message["id"], "result": response["result"]})
        elif method == "unsupported":
            send({"id": message["id"], "error": {"code": -32601, "message": "unsupported"}})
        elif method == "echo":
            send({"method": "window/logMessage", "params": {"type": 3, "message": "测试日志"}})
            send({"id": message["id"], "result": message["params"]})
        elif method == "shutdown":
            send({"id": message["id"], "result": None})


if __name__ == "__main__":
    main()
