"""按 Java 方法声明的位置，向上查询调用者，向下查询被调用的方法。"""

import json
from pathlib import Path

# 支持在 PyCharm 中直接运行本文件。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.ast.parser import node_text, parse_source, walk_nodes
from tools.filesystem.common import ToolError, ToolResult, check_integer, failure, success
from tools.static_analysis.client import JoernClient

MAX_RELATIONS = 100  # 每个方向最多返回 100 个调用位置。


def _joern_column(source: bytes, offset: int) -> int:
    """根据方法名在源码中的字节位置，计算 Joern 从 1 开始的 UTF-16 列号。"""
    start = source.rfind(b"\n", 0, offset) + 1
    prefix = source[start:offset].decode("utf-8")
    return len(prefix.encode("utf-16-le")) // 2 + 1


def _declaration_columns(root: str | Path, path: str) -> dict[tuple[str, int, int], int]:
    """按方法名、声明行和 Joern 列号，查找对应的 AST 声明名称的 UTF-8 字节列。"""
    _, _, source, tree = parse_source(root, path)
    columns = {}
    for declaration in walk_nodes(tree.root_node):
        if declaration.type not in ("method_declaration", "constructor_declaration"):
            continue
        node = declaration.child_by_field_name("name")
        if node is None:
            continue
        name = node_text(source, node)
        if declaration.type == "constructor_declaration":
            name = "<init>"
        line = node.start_point.row + 1
        column = _joern_column(source, node.start_byte)
        columns[name, line, column] = node.start_point.column
    return columns


def _method_location(root: str | Path, path: str, line: int, column: int) -> tuple[str, str, int, int]:
    """用源码坐标定位声明，返回相对路径、方法名和 Joern 使用的起始行列。"""
    check_integer(line, "line", 1, 2147483647)
    check_integer(column, "column", 0, 2147483647)
    relative, language, source, tree = parse_source(root, path)
    if language != "java":
        raise ToolError("UNSUPPORTED_LANGUAGE", "当前只支持 Java 方法。")

    # 与 AST 工具一致，输入列是从 0 开始的 UTF-8 字节偏移。光标可以落在名称中间。
    point = (line - 1, column)
    node = tree.root_node.descendant_for_point_range(point, point)
    declaration = node.parent if node else None
    if not declaration or declaration.type not in ("method_declaration", "constructor_declaration"):
        raise ToolError("METHOD_NOT_FOUND", "请将位置指向方法或构造方法的声明名称。")
    if declaration.child_by_field_name("name") != node:
        raise ToolError("METHOD_NOT_FOUND", "位置未落在方法名称上。")

    name = node_text(source, node)
    if declaration.type == "constructor_declaration":
        name = "<init>"
    joern_column = _joern_column(source, node.start_byte)
    return relative, name, line, joern_column

# 调用图分析：梳理上下游方法之间的调用关系
def analyze_call_graph(
    root: str | Path, path: str, line: int, column: int, direction: str = "both",
    depth: int | None = None, include_external: bool = False,
) -> ToolResult:
    """调用图分析：梳理上下游方法之间的调用关系，
    从一个 Java 方法或构造方法出发，查谁调用了它、它又调用了谁。

    适合跨文件追踪多层调用，例如从 Controller 跟到 Service。请把位置指向声明处的
    方法名。如果手里只有调用位置，先用 find_definition 找到声明。
    默认只分析项目内部代码，每个方向最多返回 100 条调用关系。
    结果只反映 Joern 能识别的静态调用关系，列表顺序不代表运行顺序，空列表也可能是索引不完整。

    Args:
        root: 授权项目根目录，须与已启动的 Joern 容器挂载的 /project 对应。
        path: 方法声明所在的 Java 文件路径，相对于 root。
        line: 声明处的方法名所在行，从 1 开始。
        column: 方法名所在列，从行首按 UTF-8 字节计数，从 0 开始，建议指向名称首字节。
        direction: "callers" 向上查调用者，"callees" 向下查被调用者，默认 "both" 双向查询。
        depth: 最多向每个方向追踪几层。传正整数，1 只查直接调用，默认 None 不限层数。
        include_external: 默认 False，只显示项目内部方法。传 True 也显示各层直接相邻的
            外部方法（如 JDK 方法），但不会继续追踪外部方法的内部调用。

    Returns:
        success 表示查询是否成功。失败时 data 为 None，error 提供错误码 code 和原因 message。
        成功时 data.target 是目标方法。只返回所选方向的列表，data.callers 是上游，data.callees 是下游。
        每个方法包含 method_name（构造方法为 <init>）、full_name（完整签名）和 external（是否外部）。
        内部方法的 path、line、column 指向声明名称起点，可直接用于下次查询。能识别所属类时
        还会返回 class_name。外部方法不提供声明坐标。
        每条关系的 depth 表示层数，call_line（如有）是调用者发起调用的行号。同一方法可有多个调用位置。
        从第 2 层起，via 和 via_line 标明上一层方法的完整签名和声明行。
        上游关系读作“当前方法调用 via”，下游关系读作“via 调用当前方法”。
        每个方向最多返回 100 条关系。meta.truncated 表示是否超出数量上限，
        meta.skipped 统计整理结果时因无法匹配声明或缺少上一层记录而跳过的条数。
    """
    try:
        if direction not in ("callers", "callees", "both"):
            raise ToolError("INVALID_ARGUMENT", "direction 必须是 callers、callees 或 both。")
        if depth is not None:
            check_integer(depth, "depth", 1, 2147483647)
        if not isinstance(include_external, bool):
            raise ToolError("INVALID_ARGUMENT", "include_external 必须是布尔值。")
        relative, name, row, col = _method_location(root, path, line, column)
        client = JoernClient()
        project = client.initialize_project(root)

        # 固定查询模板，只传入经过转义的字符串和已校验的坐标。查询前核对当前工作区。
        # 在 Joern 内部按层遍历，避免每查一个方法就发一次 HTTP 请求。
        statement = f"""{{
          require(workspace.getActiveProject.exists(_.name == "{project['name']}"))
          type JMethod = io.shiftleft.codepropertygraph.generated.nodes.Method
          val maxDepth = {depth or 0}
          val limit = {MAX_RELATIONS + 1}
          def info(m: JMethod) = {{
            val obj = ujson.Obj("method_name" -> m.name, "full_name" -> m.fullName, "external" -> m.isExternal)
            if (!m.isExternal) {{
              m.typeDecl.name.headOption.foreach(cls => obj("class_name") = cls)
              obj("path") = m.filename
              m.lineNumber.foreach(n => obj("line") = n)
              m.columnNumber.foreach(n => obj("column") = n)
            }}
            obj
          }}

          def trace(start: JMethod, upstream: Boolean) = {{
            // 队列保存方法、层数、结果编号。编号 0 代表查询起点。
            val queue = scala.collection.mutable.Queue((start, 0, 0))
            val seen = scala.collection.mutable.Set(start.id)
            val rows = ujson.Arr()
            while (queue.nonEmpty && rows.arr.size < limit) {{
              val (current, level, parent) = queue.dequeue()
              val edges = if (upstream) {{
                current.callIn.map(c => (c.method, c.lineNumber))
              }} else {{
                val calls = current.call.filterNot(_.name.startsWith("<operator>"))
                calls.flatMap(c => c.callee.map(dest => (dest, c.lineNumber)))
              }}
              // 外部方法仅按需展示。跳过没有源码声明的自动生成方法。
              val visible = edges.filter {{ case (m, _) =>
                if (m.isExternal) {str(include_external).lower()}
                else m.filename.endsWith(".java") && m.lineNumber.isDefined && m.columnNumber.isDefined &&
                  m.code != "<empty>" && m.name != "<clinit>"
              }}
              val distance = level + 1
              visible.take(limit - rows.arr.size).foreach {{ case (m, at) =>
                val row = info(m)
                row("depth") = distance
                row("parent") = parent
                at.foreach(n => row("call_line") = n)
                rows.arr += row
                // 保留每个调用位置，但同一个方法只展开一次，避免循环调用导致死循环。
                if (!m.isExternal && (maxDepth == 0 || distance < maxDepth) && seen.add(m.id)) {{
                  queue.enqueue((m, distance, rows.arr.size))
                }}
              }}
            }}
            rows
          }}
          val found = cpg.method.nameExact({json.dumps(name, ensure_ascii=False)}).filter {{ m =>
            m.filename == {json.dumps(relative, ensure_ascii=False)} &&
              m.lineNumber.contains({row}) && m.columnNumber.contains({col})
          }}
          ujson.write(ujson.Arr.from(found.take(2).map {{ m =>
            val result = ujson.Obj("target" -> info(m))
            if ("{direction}" != "callees") result("callers") = trace(m, true)
            if ("{direction}" != "callers") result("callees") = trace(m, false)
            result
          }}))
        }}"""
        output = client.query(statement)
        # Joern 控制台最后一行是 val resN: String = "..."，其中 JSON 被转义了一次。
        try:
            last_line = output.splitlines()[-1]
            encoded = last_line.partition(" = ")[2]
            json_text = json.loads(encoded)
            matches = json.loads(json_text)
        except (IndexError, ValueError, TypeError):
            raise ToolError("PROTOCOL_ERROR", "无法解析 Joern 返回的调用关系。") from None
        if not isinstance(matches, list):
            raise ToolError("PROTOCOL_ERROR", "Joern 返回的调用关系不是列表。")
        if not matches:
            raise ToolError("METHOD_NOT_FOUND", "CPG 未匹配到该声明，请核对源码和容器挂载目录。")
        if len(matches) > 1:
            raise ToolError("AMBIGUOUS_METHOD", "同一位置匹配到多个方法，无法唯一定位。")

        data = matches[0]
        # 每个文件只建立一次列号对照表。光标可能在名称中间，返回时统一用名称起点。
        columns = {relative: _declaration_columns(root, relative)}
        target = data["target"]
        target["column"] = columns[relative][name, row, col]
        truncated = False
        skipped = 0
        for key in ("callers", "callees"):
            if key not in data:
                continue
            # 每个方向多取一条，用于区分刚好达到上限和实际发生截断。
            rows = data[key]
            if len(rows) > MAX_RELATIONS:
                truncated = True
            data[key] = []
            indexed = {0: target}
            for index, method in enumerate(rows[:MAX_RELATIONS], start=1):
                # 枚举等可能有编译器生成的方法。没有真实声明时，不返回假坐标或断开的子链。
                parent = indexed.get(method.pop("parent"))
                if parent is None:
                    skipped += 1
                    continue
                if not method["external"]:
                    filename = method["path"]
                    if filename not in columns:
                        columns[filename] = _declaration_columns(root, filename)
                    position = (method["method_name"], method["line"], method["column"])
                    column = columns[filename].get(position)
                    if column is None:
                        skipped += 1
                        continue
                    method["column"] = column
                if method["depth"] > 1:
                    method["via"] = parent["full_name"]
                    method["via_line"] = parent["line"]
                indexed[index] = method
                data[key].append(method)
        return success(data, truncated=truncated, skipped=skipped)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)


def main() -> None:
    """用 mini-shop 的 OrderService.buy() 测试两个方向的多层调用。"""
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    root = r"D:\utils\agent\test-shop-project"
    path = "mini-shop/src/main/java/com/example/shop/service/OrderService.java"
    line = 25
    column = 30
    result = analyze_call_graph(root, path, line, column, direction="both", depth=None, include_external=False)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
