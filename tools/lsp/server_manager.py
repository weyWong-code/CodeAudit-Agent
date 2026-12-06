"""读取配置、启动并复用 JDT LS，管理文档和只读语义查询。"""

import atexit
import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from dotenv import dotenv_values

from tools.filesystem.common import (
    ToolError,
    ToolResult,
    check_integer,
    failure,
    project_root,
    read_text,
    safe_path,
    success,
)
from .client import LspClient
from .language_registry import get_language

logger = logging.getLogger(__name__)
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
SERVERS: dict[str, "JavaServer"] = {}
SERVER_LOCK = threading.RLock()
LIMITATIONS = "自动构建、Maven/Gradle 导入及依赖下载已禁用；依赖缺失或未纳入源码路径可能使语义结果不完整。"


def load_config() -> dict[str, Path]:
    """从宿主环境及项目 .env 读取三个 JDTLS 路径，检查已有程序，不下载依赖。"""
    values = dotenv_values(ENV_FILE)
    config = {}
    for name in ("JDTLS_JAVA_PATH", "JDTLS_HOME", "JDTLS_WORKSPACE"):
        value = os.environ.get(name) or values.get(name)
        if not value:
            raise ToolError("SERVER_NOT_CONFIGURED", f"缺少配置 {name}。")
        config[name] = Path(value).expanduser().resolve()
    if not config["JDTLS_JAVA_PATH"].is_file():
        raise ToolError("SERVER_NOT_INSTALLED", "JDTLS_JAVA_PATH 指向的 Java 程序不存在。")
    config_file = config["JDTLS_HOME"] / "config_win" / "config.ini"
    if not config_file.is_file():
        raise ToolError("SERVER_NOT_INSTALLED", "JDT LS Windows 配置目录不存在。")
    return config


def server_settings(root: Path) -> dict[str, Any]:
    """为 root 创建默认只读分析设置，禁用构建工具导入和自动下载。"""
    source_paths = []
    for relative in ("src/main/java", "src/test/java", "src"):
        source_path = root / relative
        if source_path.is_dir():
            source_paths.append(relative)
    if "src/main/java" in source_paths:
        source_paths.remove("src")
    if not source_paths:
        source_paths = ["."]
    java_settings = {
        "autobuild": {"enabled": False},
        "import": {
            "maven": {"enabled": False, "offline": {"enabled": True}},
            "gradle": {"enabled": False, "wrapper": {"enabled": False}, "offline": {"enabled": True}},
        },
        "maven": {"downloadSources": False, "updateSnapshots": False},
        "configuration": {"updateBuildConfiguration": "disabled", "detectJdksAtStart": False},
        "project": {
            "sourcePaths": source_paths,
            "referencedLibraries": [],
            "importOnFirstTimeStartup": "automatic",
        },
        "symbols": {"includeSourceMethodDeclarations": True},
        "progressReports": {"enabled": True},
    }
    return {"java": java_settings}


def to_lsp_position(text: str, line: int, column: int, encoding: str = "utf-16") -> dict[str, int]:
    """将 text 中 1 起始 line、0 起始 UTF-8 column 转成 encoding 对应的 LSP 位置字典。"""
    lines = text.split("\n")
    check_integer(line, "line", 1, len(lines))
    current = lines[line - 1].removesuffix("\r")
    encoded = current.encode("utf-8")
    check_integer(column, "column", 0, len(encoded))
    try:
        prefix_bytes = encoded[:column]
        prefix = prefix_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("INVALID_POSITION", "column 必须位于完整 UTF-8 字符的边界。") from None
    if encoding == "utf-16":
        character = len(prefix.encode("utf-16-le")) // 2
    elif encoding == "utf-8":
        character = column
    elif encoding == "utf-32":
        character = len(prefix)
    else:
        raise ToolError("UNSUPPORTED_ENCODING", f"不支持 LSP 位置编码 {encoding}。")
    return {"line": line - 1, "character": character}


def from_lsp_position(text: str, position: dict[str, int], encoding: str) -> tuple[int, int]:
    """将服务器位置转换为 1 起始行号及 UTF-8 字节列号，返回行列二元组。"""
    lines = text.split("\n")
    line = position["line"]
    character = position["character"]
    check_integer(line, "LSP line", 0, len(lines) - 1)
    current = lines[line].removesuffix("\r")
    codec = {"utf-8": "utf-8", "utf-16": "utf-16-le", "utf-32": "utf-32-le"}[encoding]
    unit = {"utf-8": 1, "utf-16": 2, "utf-32": 4}[encoding]
    encoded = current.encode(codec)
    check_integer(character, "LSP character", 0, len(encoded) // unit)
    try:
        byte_offset = character * unit
        prefix_bytes = encoded[:byte_offset]
        prefix = prefix_bytes.decode(codec)
    except UnicodeDecodeError:
        raise ToolError("INVALID_POSITION", "服务器位置落在字符编码中间。") from None
    return line + 1, len(prefix.encode("utf-8"))


def uri_path(root: Path, uri: str) -> Path:
    """将本地 file URI 转为已校验的项目路径，拒绝远程、外部或反编译 URI。"""
    parsed = urlparse(uri)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        raise ToolError("EXTERNAL_LOCATION", "结果不是项目内的本地源码文件。")
    value = unquote(parsed.path)
    if os.name == "nt" and len(value) >= 3 and value[0] == "/" and value[2] == ":":
        value = value[1:]
    return safe_path(root, value)


class JavaServer:
    """管理一个授权项目对应的 JDT LS 会话；所有查询共享客户端和文档状态。"""

    def __init__(self, root: Path) -> None:
        """为 root 创建独立工作空间、启动进程并完成 initialize/initialized。"""
        config = load_config()
        self.root = root
        self.lock = threading.RLock()
        self.documents: dict[str, tuple[int, str]] = {}
        home = config["JDTLS_HOME"]
        plugins = home / "plugins"
        launchers = list(plugins.glob("org.eclipse.equinox.launcher_*.jar"))
        if len(launchers) != 1:
            raise ToolError("SERVER_NOT_INSTALLED", "JDT LS 应存在唯一的 Equinox 启动 JAR。")
        root_key = os.path.normcase(str(root))
        root_bytes = root_key.encode("utf-8")
        digest = hashlib.sha256(root_bytes).hexdigest()
        # 每个项目及宿主进程各自持有工作空间，防止多个 Python 进程争用 Eclipse 锁。
        self.workspace = config["JDTLS_WORKSPACE"] / digest[:20] / str(os.getpid())
        configuration = self.workspace / "configuration"
        configuration.mkdir(parents=True, exist_ok=True)
        shutil.copy2(home / "config_win" / "config.ini", configuration / "config.ini")
        command = [str(config["JDTLS_JAVA_PATH"]),
            "-Declipse.application=org.eclipse.jdt.ls.core.id1",
            "-Dosgi.bundles.defaultStartLevel=4", "-Declipse.product=org.eclipse.jdt.ls.core.product",
            "-Dlog.level=WARNING", "-Xmx1G", f"-Dosgi.install.area={home.as_uri()}/",
            "-Djava.net.useSystemProxies=false", "-Dhttp.proxyHost=127.0.0.1", "-Dhttp.proxyPort=9",
            "-Dhttps.proxyHost=127.0.0.1", "-Dhttps.proxyPort=9", "-Dhttp.nonProxyHosts=",
            "-DsocksProxyHost=127.0.0.1", "-DsocksProxyPort=9",
            "--add-modules=ALL-SYSTEM", "--add-opens", "java.base/java.util=ALL-UNNAMED",
            "--add-opens", "java.base/java.lang=ALL-UNNAMED",
            "-jar", str(launchers[0]), "-configuration", str(configuration),
            "-data", str(self.workspace / "data"),
        ]
        environment = os.environ.copy()
        # 只使用本模块配置的 JVM 参数，避免宿主注入额外 Java agent 或启动参数。
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
            environment.pop(name, None)
        settings = server_settings(root)
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW
        logger.info("启动 JDT LS，项目=%s", root.name)
        # 三个管道分别用于发送协议消息、接收协议消息、读取错误日志。
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=home,
            env=environment,
            creationflags=flags,
        )
        root_uri = root.as_uri()
        self.client = LspClient(self.process, root_uri, settings)
        try:
            params = {
                "processId": os.getpid(), "rootUri": root_uri,
                "workspaceFolders": [{"uri": root_uri, "name": root.name}],
                "capabilities": {
                    "general": {"positionEncodings": ["utf-16"]},
                    "workspace": {"configuration": True, "workspaceFolders": True, "applyEdit": False},
                    "window": {"workDoneProgress": True},
                    "textDocument": {"definition": {"linkSupport": True}, "implementation": {"linkSupport": True}},
                },
                "initializationOptions": {"settings": settings, "bundles": [], "extendedClientCapabilities": {}},
            }
            # initialize 响应声明服务器能力；收到响应后再发送 initialized 通知。
            result = self.client.request("initialize", params, timeout=120)
            self.client.capabilities = result.get("capabilities", {})
            self.client.encoding = self.client.capabilities.get("positionEncoding", "utf-16")
            if self.client.encoding not in {"utf-8", "utf-16", "utf-32"}:
                raise ToolError("UNSUPPORTED_ENCODING", "服务器返回不支持的位置编码。")
            self.client.notify("initialized", {})
            self.client.notify("workspace/didChangeConfiguration", {"settings": settings})
        except Exception:
            self.close()
            raise

    def sync_document(self, path: Path, text: str) -> None:
        """将 path 的 text 同步到服务器内存，无返回值；内容未变时不重复发送。"""
        uri = path.as_uri()
        previous = self.documents.get(uri)
        if previous is None:
            document = {"uri": uri, "languageId": "java", "version": 1, "text": text}
            self.client.notify("textDocument/didOpen", {"textDocument": document})
            self.documents[uri] = (1, text)
            return

        old_version, old_text = previous
        if old_text == text:
            return

        version = old_version + 1
        sync = self.client.capabilities.get("textDocumentSync", {})
        if isinstance(sync, dict):
            change_kind = sync.get("change", 0)
        else:
            change_kind = sync

        change = {"text": text}
        if change_kind == 2:
            # 增量同步需要指定替换范围；这里用新内容替换整个旧文档。
            old_lines = old_text.split("\n")
            last_line = old_lines[-1].removesuffix("\r")
            last_column = len(last_line.encode("utf-8"))
            end = to_lsp_position(old_text, len(old_lines), last_column, self.client.encoding)
            change["range"] = {"start": {"line": 0, "character": 0}, "end": end}
        elif change_kind != 1:
            raise ToolError("UNSUPPORTED_CAPABILITY", "服务器不支持文档变更同步。")

        # 全量同步（change_kind == 1）只发送 text，不附带 range。
        params = {
            "textDocument": {"uri": uri, "version": version},
            "contentChanges": [change],
        }
        self.client.notify("textDocument/didChange", params)
        self.documents[uri] = (version, text)

    def query(self, method: str, capability: str, params: dict[str, Any]) -> Any:
        """等待项目就绪并检测 capability 后执行 method，返回真实服务器结果。"""
        self.client.wait_ready()
        if not self.client.supports(capability):
            raise ToolError("UNSUPPORTED_CAPABILITY", f"语言服务器不支持 {method}。")
        return self.client.request(method, params)

    def close(self) -> None:
        """关闭已打开文档，执行 shutdown/exit，必要时终止进程并释放管道。"""
        with self.lock:
            try:
                if self.process.poll() is None:
                    for uri in self.documents:
                        self.client.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
                    self.documents.clear()
                    self.client.request("shutdown", timeout=5)
                    self.client.notify("exit", {})
                    self.process.wait(timeout=5)
            except (ToolError, OSError, subprocess.TimeoutExpired):
                if self.process.poll() is None:
                    self.process.terminate()
            finally:
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
                for thread in self.client.threads:
                    thread.join(timeout=1)
                for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                    stream.close()


def get_server(root: Path) -> JavaServer:
    """返回 root 对应的复用实例，退出的实例在下次调用时重建。"""
    key = os.path.normcase(str(root))
    with SERVER_LOCK:
        server = SERVERS.get(key)
        if server is not None and server.process.poll() is not None:
            server.close()
            del SERVERS[key]
            server = None
        if server is None:
            server = JavaServer(root)
            SERVERS[key] = server
        return server


def close_servers(root: str | Path | None = None) -> None:
    """审计结束时关闭指定 root 的会话，root 为 None 时关闭全部实例。"""
    key = None
    if root is not None:
        resolved_root = project_root(root)
        key = os.path.normcase(str(resolved_root))
    with SERVER_LOCK:
        for registered in list(SERVERS):
            if key is None or registered == key:
                server = SERVERS.pop(registered)
                server.close()


def normalize_locations(server: JavaServer, response: Any) -> ToolResult:
    """按 server 的根目录和编码整理 response，返回含精简位置列表的统一工具响应。"""
    raw_items = response or []
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    items = []
    skipped = 0
    truncated = False
    output_chars = 0
    seen = set()
    for entry in raw_items:
        # 工作区符号把位置放在 location 中；普通位置和位置链接直接提供字段。
        location = entry.get("location", entry)
        uri = location.get("uri")
        if not uri:
            uri = location.get("targetUri")
        region = location.get("range")
        if not region:
            region = location.get("targetSelectionRange")
        if not region:
            region = location.get("targetRange")
        if not uri or not region:
            skipped += 1
            continue
        try:
            # 校验结果路径后才读取源码，利用源码把服务器列号转换为 UTF-8 字节列号。
            path = uri_path(server.root, uri)
            get_language(path)
            text, _ = read_text(server.root, path)
            start_line, start_column = from_lsp_position(text, region["start"], server.client.encoding)
            end_line, end_column = from_lsp_position(text, region["end"], server.client.encoding)
        except (OSError, ToolError, ValueError, KeyError):
            skipped += 1
            continue
        relative_path = path.relative_to(server.root)
        item = {
            "path": relative_path.as_posix(),
            "start_line": start_line,
            "start_column": start_column,
            "end_line": end_line,
            "end_column": end_column,
        }
        for field in ("name", "kind"):
            if field in entry:
                item[field] = entry[field]
        serialized = json.dumps(item, ensure_ascii=False)
        if serialized in seen:
            continue
        if len(items) >= 200 or output_chars + len(serialized) > 60000:
            truncated = True
            break
        seen.add(serialized)
        output_chars += len(serialized)
        items.append(item)
    if items:
        status = "ok"
    elif skipped:
        status = "filtered"
    else:
        status = "not_found"
    diagnostic_errors = sum(server.client.diagnostics.values())
    return success(
        items,
        status=status,
        truncated=truncated,
        skipped_locations=skipped,
        position_encoding="utf-8",
        diagnostic_errors=diagnostic_errors,
        limitations=LIMITATIONS,
    )


def run_position_query(root: str | Path, path: str, line: int, column: int, method: str, capability: str) -> ToolResult:
    """校验 root 内 path 的行列，检查 capability 并执行 method，返回统一工具响应。"""
    logger.info("执行 LSP %s", method)
    try:
        root = project_root(root)
        source_path = safe_path(root, path)
        get_language(source_path)
        text, _ = read_text(root, source_path)
        # 启动服务器前先校验坐标，避免为无效参数创建进程。
        to_lsp_position(text, line, column)
        server = get_server(root)
        with server.lock:
            server.client.wait_ready()
            server.sync_document(source_path, text)
            position = to_lsp_position(text, line, column, server.client.encoding)
            params = {
                "textDocument": {"uri": source_path.as_uri()},
                "position": position,
            }
            if method == "textDocument/references":
                params["context"] = {"includeDeclaration": False}
            # 先查看服务器原始响应，再整理为工具返回值，便于分别设置断点。
            response = server.query(method, capability, params)
            result = normalize_locations(server, response)
            return result
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


atexit.register(close_servers)
