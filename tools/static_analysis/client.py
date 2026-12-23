"""本机 Joern Server 的同步 HTTP 客户端，仅供受信任的 Python 代码调用。"""

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath

import httpx

from tools.filesystem.common import ToolError, project_root


def _project_name(root: Path, server_path: str) -> str:
    """用本地目录、容器路径和文件内容生成稳定的 Joern 项目名。"""
    digest = hashlib.sha256()
    digest.update(os.path.normcase(str(root)).encode("utf-8"))
    digest.update(b"\0" + server_path.encode("utf-8"))

    # 同一份源码即使修改时间变化也可复用，增删、改名和修改内容都会改变版本。
    def scan_failed(error: OSError) -> None:
        """目录不可读时中止，避免用不完整的文件清单判断缓存。"""
        raise ToolError("IO_ERROR", f"无法遍历项目目录：{error.filename}") from error

    for directory, folders, files in root.walk(on_error=scan_failed):
        folders.sort()
        for name in folders + files:
            path = directory / name
            if path.is_symlink() or path.is_junction():
                raise ToolError("SYMLINK_NOT_ALLOWED", "项目中不能包含符号链接或目录联接。")
        for name in sorted(files):
            path = directory / name
            if not path.is_file():
                raise ToolError("INVALID_PATH", "仅支持普通项目文件。")
            relative = path.relative_to(root).as_posix()
            digest.update(b"\0" + relative.encode("utf-8") + b"\0")
            with path.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return "codeaudit_" + digest.hexdigest()[:24]


class JoernClient:
    """连接一个本机 Joern 服务。工作区的当前项目由服务端维护，按顺序操作。"""

    def __init__(self, port: int = 8080, token: str | None = None, timeout: float = 180) -> None:
        """仅保存本机端口、服务令牌和超时秒数。Joern Server 由用户手动管理。"""
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ToolError("INVALID_ARGUMENT", "Joern 端口必须是 1 到 65535 的整数。")
        self.url = f"http://127.0.0.1:{port}/query-sync"
        self.token = token or os.getenv("JOERN_SERVER_AUTH_TOKEN")
        self.timeout = timeout

    def query(self, statement: str, *, timeout: float | None = None) -> str:
        """执行可信 Joern 语句并返回控制台文本。禁止直接拼接模型或源码提供的指令。"""
        if not statement.strip():
            raise ToolError("INVALID_ARGUMENT", "Joern 查询不能为空。")
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            # 本地请求不走系统代理，避免将认证信息和查询内容发送给代理。
            response = httpx.post(
                self.url, json={"query": statement}, headers=headers,
                timeout=self.timeout if timeout is None else timeout, trust_env=False,
            )
            response.raise_for_status()
            result = response.json()
        except httpx.TimeoutException as error:
            raise ToolError("REQUEST_TIMEOUT", "Joern 请求超时，服务端可能仍在执行。") from error
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in (401, 403):
                raise ToolError("AUTH_FAILED", "Joern 拒绝访问，请检查服务令牌。") from error
            raise ToolError("HTTP_ERROR", f"Joern 返回 HTTP {status}。") from error
        except httpx.RequestError as error:
            message = f"无法连接 {self.url}，请先手动启动 Joern Server 并检查 Docker 端口映射。"
            raise ToolError("CONNECTION_ERROR", message) from error
        except ValueError as error:
            raise ToolError("PROTOCOL_ERROR", "Joern 返回的内容不是有效 JSON。") from error

        if not isinstance(result, dict) or "success" not in result:
            raise ToolError("PROTOCOL_ERROR", "Joern 响应缺少 success 字段。")
        if result["success"] is not True:
            reason = result.get("stderr") or result.get("err") or result.get("stdout")
            raise ToolError("QUERY_FAILED", str(reason or "Joern 查询失败。")[:800])
        if not isinstance(result.get("stdout"), str):
            raise ToolError("PROTOCOL_ERROR", "Joern 响应缺少 stdout 文本。")

        # 4.0.715 的解释器可能在 HTTP 200、success=true 时把 Scala 错误写入 stdout。
        output = re.sub(r"\x1b\[[0-9;]*m", "", result["stdout"]).strip()
        if re.search(r"^-- .*Error:|^[\w.$]+(?:Exception|Error)(?::|$)", output, re.MULTILINE):
            raise ToolError("QUERY_FAILED", output[:800])
        return output

    def check_connection(self) -> bool:
        """用简单表达式检查认证和解释器是否可用，成功返回 True，失败抛出 ToolError。"""
        output = self.query('"JOERN_READY"', timeout=min(30, self.timeout))
        if not output.endswith('"JOERN_READY"'):
            raise ToolError("PROTOCOL_ERROR", "Joern 未返回预期的连接检查结果。")
        return True

    def initialize_project(self, root: str | Path, server_path: str = "/project") -> dict[str, str | bool]:
        """root 是本地项目，server_path 是它在容器内的挂载目录。返回项目名及复用状态。"""
        mount = PurePosixPath(server_path)
        if not mount.is_absolute() or ".." in mount.parts or mount == PurePosixPath("/"):
            raise ToolError("INVALID_PATH", "请指定容器内的项目绝对路径。")
        name = _project_name(project_root(root), str(mount))
        # importCode 读取的是容器路径。用 JSON 字符串转义路径中的引号等特殊字符。
        source = json.dumps(str(mount), ensure_ascii=False)
        # 查询真实工作区，避免 Python 重启后重复构建，或服务重启后误用本地缓存。
        statement = f"""{{
          val name = "{name}"
          val reused = workspace.project(name).isDefined
          if (reused) open(name) else importCode({source}, name)
          require(workspace.getActiveProject.exists(_.name == name) && cpg.metaData.nonEmpty)
          if (reused) "CPG_REUSED" else "CPG_IMPORTED"
        }}"""
        output = self.query(statement)
        if not output.endswith(('"CPG_IMPORTED"', '"CPG_REUSED"')):
            raise ToolError("PROJECT_NOT_READY", "Joern 未确认项目已加载，请检查挂载路径。")
        return {"name": name, "reused": output.endswith('"CPG_REUSED"')}


def main() -> None:
    """手动测试本机 Joern Server 的连接、项目导入、查询和 CPG 复用。"""
    from dotenv import load_dotenv

    # 从工程根目录加载令牌，避免受 PyCharm 工作目录影响。
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    root = Path(r"D:\utils\agent\test-shop-project")
    server_path = "/project"

    client = JoernClient()
    print("1. 已创建 JoernClient，服务地址：", client.url)

    connected = client.check_connection()
    print("2. 服务连接检查：", connected)

    project = client.initialize_project(root, server_path)
    print("3. 初始化项目：", project)

    metadata = client.query("cpg.metaData.l")
    print("4. CPG 元数据：", metadata)

    methods = client.query('cpg.method.name("login").fullName.l')
    print("5. login 方法完整名称：", methods)

    # 项目没有变化时，第二次应返回相同的项目名和 reused=True。
    second = client.initialize_project(root, server_path)
    print("6. 再次初始化项目：", second)
    print("CPG 复用成功：", second["name"] == project["name"] and second["reused"])


if __name__ == "__main__":
    main()
