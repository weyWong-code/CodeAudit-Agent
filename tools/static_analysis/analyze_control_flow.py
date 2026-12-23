"""查询 Java 方法内部的控制流，并复用已有的 AST 定位和 Joern 客户端。"""

import base64
import json
from pathlib import Path

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.filesystem.common import ToolError, ToolResult, failure, success
from tools.static_analysis.analyze_call_graph import _declaration_columns, _method_location
from tools.static_analysis.client import JoernClient


def _query_method(
    root: str | Path, path: str, line: int, column: int, query: str, *, data_flow: bool = False,
) -> ToolResult:
    """定位一个 Java 方法，执行三个工具内部的固定查询。query 不接受调用方提供的脚本。"""
    try:
        relative, name, row, col = _method_location(root, path, line, column)
        client = JoernClient()
        project = client.initialize_project(root)

        # 重启后有时只有源码结构，没有控制流索引。不能把索引缺失当成没有路径。
        # 数据流和污点分析需要额外的 dataflowOss 层，同一个 CPG 只需生成一次。
        statement = f"""locally {{
          require(workspace.getActiveProject.exists(_.name == "{project['name']}"))
          val matches = cpg.method.nameExact({json.dumps(name, ensure_ascii=False)}).filter {{ m =>
            m.filename == {json.dumps(relative, ensure_ascii=False)} &&
              m.lineNumber.contains({row}) && m.columnNumber.contains({col})
          }}.take(2).toList
          val overlays = cpg.metaData.head.overlays
          val result = if (matches.isEmpty) {{
            ujson.Obj("error" -> "METHOD_NOT_FOUND")
          }} else if (matches.size > 1) {{
            ujson.Obj("error" -> "AMBIGUOUS_METHOD")
          }} else if (!overlays.contains("controlflow")) {{
            ujson.Obj("error" -> "INDEX_NOT_READY")
          }} else {{
            if ({str(data_flow).lower()} && !overlays.contains("dataflowOss")) run.ossdataflow
            val m = matches.head
            def node(n: io.shiftleft.codepropertygraph.generated.nodes.AstNode) = {{
              val obj = ujson.Obj("id" -> n.id.toString, "type" -> n.label, "code" -> n.code)
              n.lineNumber.foreach(line => obj("line") = line)
              obj
            }}
            val data = {{
              {query}
            }}
            data("full_name") = m.fullName
            data
          }}
          java.util.Base64.getEncoder.encodeToString(ujson.writeToByteArray(result))
        }}"""
        output = client.query(statement)
        # 源码中有引号或换行时，Joern 控制台会改变字符串的引号格式。
        # 传输时统一用 Base64，避免把源码里的转义字符解析两次。
        try:
            encoded = output.splitlines()[-1].partition(" = ")[2]
            payload = base64.b64decode(json.loads(encoded), validate=True)
            data = json.loads(payload)
        except (IndexError, ValueError, TypeError):
            raise ToolError("PROTOCOL_ERROR", "无法解析 Joern 返回的分析结果。") from None
        if not isinstance(data, dict):
            raise ToolError("PROTOCOL_ERROR", "Joern 未返回预期的 JSON 对象。")

        if "error" in data:
            reasons = {
                "METHOD_NOT_FOUND": "CPG 中未找到该方法，请核对源码和容器挂载路径。",
                "AMBIGUOUS_METHOD": "该位置匹配到多个方法。",
                "INDEX_NOT_READY": "CPG 缺少控制流索引，请重新构建项目索引。",
                "SOURCE_NOT_FOUND": "该方法没有指定的输入参数。",
                "SOURCE_CALL_NOT_FOUND": "指定行没有匹配的、有返回值的方法调用。",
                "AMBIGUOUS_SOURCE": "同一行有多个匹配的调用，无法唯一确定返回值来源。",
                "SINK_NOT_FOUND": "指定行没有匹配的方法调用或实参。",
                "AMBIGUOUS_SINK": "同一行有多个匹配的调用，无法唯一确定实参。",
            }
            code = data["error"]
            raise ToolError(code, reasons[code])

        columns = _declaration_columns(root, relative)
        data["target"] = {
            "method_name": name, "full_name": data.pop("full_name"), "external": False,
            "path": relative, "line": row, "column": columns[name, row, col],
        }
        truncated = data.pop("truncated")
        return success(data, truncated=truncated)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


# 控制流分析，查看方法内部的执行路径、条件分支和循环具体如何一步步执行
def analyze_control_flow(root: str | Path, path: str, line: int, column: int) -> ToolResult:
    """控制流分析：获取指定方法内部的控制流图（CFG），
    分析从方法入口到出口可能经过的分支、循环、异常及返回路径。

    当需要分析条件判断、安全校验、权限检查是否可能被绕过，
    或危险操作是否存在可达路径时，可调用本工具。

    仅提供静态控制流证据，不保证路径在运行时实际可达，
    不直接判定漏洞是否成立。
    Args:
        root: 授权项目根目录，对应 Joern 容器的 /project。
        path: Java 源文件相对路径。
        line: 方法或构造方法声明名称所在行，从 1 开始。
        column: 名称所在列，从 0 开始按 UTF-8 字节计数。

    Returns:
        data.target 是方法声明。从 entry 开始按 nodes 中的 next 编号追踪路径。
        多个后继表示分支，回到已有节点可能形成循环。exit 是方法出口编号。
        最多展示 200 个节点。meta.truncated 为真时，部分后继可能未展示。
    """
    # 按真实的 CFG 边向前走。只展开每个节点一次，保留回边，不枚举无限多条循环路径。
    query = """
        import io.shiftleft.codepropertygraph.generated.nodes.CfgNode
        val queue = scala.collection.mutable.Queue[CfgNode](m)
        val seen = scala.collection.mutable.Set(m.id)
        val nodes = ujson.Arr()
        while (queue.nonEmpty && nodes.arr.size < 200) {
          val current = queue.dequeue()
          val row = node(current)
          val next = ujson.Arr()
          current._cfgOut.collect { case child: CfgNode => child }.foreach { child =>
            next.arr += ujson.Str(child.id.toString)
            if (seen.add(child.id)) queue.enqueue(child)
          }
          row("next") = next
          nodes.arr += row
        }
        ujson.Obj("entry" -> m.id.toString, "exit" -> m.methodReturn.id.toString,
                  "nodes" -> nodes, "truncated" -> queue.nonEmpty)
    """
    return _query_method(root, path, line, column, query)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    root = r"D:\utils\agent\test-shop-project"
    path = "mini-shop/src/main/java/com/example/shop/service/OrderService.java"

    result = analyze_control_flow(root, path, 25, 30)
    print(json.dumps(result, ensure_ascii=False, indent=2))
