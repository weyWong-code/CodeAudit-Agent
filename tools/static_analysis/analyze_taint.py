"""用 Joern 追踪 Java 形参或调用返回值到指定实参的传播路径。"""

import json
from pathlib import Path

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.filesystem.common import ToolError, ToolResult, check_integer, failure
from tools.static_analysis.analyze_call_graph import _method_location
from tools.static_analysis.analyze_control_flow import _query_method


def analyze_taint(
    root: str | Path, path: str, line: int, column: int,
    source_parameter: str | None = None, sink_line: int | None = None,
    sink_method: str | None = None, argument_index: int = 1, *,
    source_call: str | None = None, source_call_line: int | None = None,
    sink_path: str | None = None, sink_decl_line: int | None = None,
    sink_decl_column: int | None = None, max_depth: int = 4,
) -> ToolResult:
    """污点分析：追踪指定 Source 到 Sink 的数据传播路径，辅助分析
    SQL 注入、命令注入、路径穿越、XSS 等漏洞。

    支持方法形参或调用返回值作为 Source，指定调用实参作为 Sink，
    支持方法内部、跨方法及跨文件传播分析。

    仅提供静态数据传播证据，不判断安全校验是否有效、运行时是否可达
    或漏洞是否成立。

    Args:
        root: 授权项目根目录，对应 Joern 容器的 /project。
        path: 起点所在的 Java 文件，相对于 root。
        line: 包含起点的方法声明名称所在行，所有行号从 1 开始。
        column: 声明名称所在列，所有列号从 0 开始按 UTF-8 字节计数。
        source_parameter: 以形参为起点时填写形参名，与 source_call 二选一。
        sink_line: 必填，终点调用所在行。
        sink_method: 必填，终点调用的方法名，例如 expressFee。
        argument_index: 要检查的实参序号，从 1 开始，默认检查第一个实参。
        source_call: 以调用返回值为起点时填写调用名，例如 getCoupon。
        source_call_line: source_call 所在行，使用返回值时必填。
        sink_path: 终点所在文件，省略时沿用 path。跨文件时须同时指定终点方法声明行列。
        sink_decl_line: 包含终点调用的方法声明行，与 sink_decl_column 一起填写。
        sink_decl_column: 终点方法声明名称所在列。省略声明行列时在起点方法内找调用。
        max_depth: Joern 跨方法调用深度，取值 0 到 8，默认 4，传 0 只查方法内部。

    Returns:
        data.target 为起点所在方法，source 是起点，sink 标明调用和实参。
        paths 按传播顺序保留每条路径的全部节点，含类型、代码、路径、行号和所属方法。
        最多 20 条路径，超出时 meta.truncated 为真。缺失的节点位置以 null 表示。
        找不到指定起点或终点会返回错误。空列表仅表示本次静态分析未找到传播路径。
    """
    try:
        if sink_line is None:
            raise ToolError("INVALID_ARGUMENT", "请指定终点调用行 sink_line。")
        check_integer(sink_line, "sink_line", 1, 2147483647)
        check_integer(argument_index, "argument_index", 1, 2147483647)
        check_integer(max_depth, "max_depth", 0, 8)
        if not isinstance(sink_method, str) or not sink_method.strip():
            raise ToolError("INVALID_ARGUMENT", "sink_method 必须是非空的方法名。")

        # 形参直接按名称找。调用返回值要同时匹配调用行，避免选中其他位置的同名调用。
        if source_parameter is not None:
            if source_call is not None or source_call_line is not None:
                raise ToolError("INVALID_ARGUMENT", "形参和调用返回值只能选择一种起点。")
            if not isinstance(source_parameter, str) or not source_parameter.strip():
                raise ToolError("INVALID_ARGUMENT", "source_parameter 必须是非空的形参名。")
            name = json.dumps(source_parameter, ensure_ascii=False)
            source_query = f"m.parameter.nameExact({name}).filter(_.index > 0)"
            missing_source = "SOURCE_NOT_FOUND"
        else:
            if not isinstance(source_call, str) or not source_call.strip() or source_call_line is None:
                raise ToolError("INVALID_ARGUMENT", "请指定形参，或同时填写 source_call 和 source_call_line。")
            check_integer(source_call_line, "source_call_line", 1, 2147483647)
            name = json.dumps(source_call, ensure_ascii=False)
            source_query = f'm.call.nameExact({name}).lineNumber({source_call_line}).filter(_.typeFullName != "void")'
            missing_source = "SOURCE_CALL_NOT_FOUND"

        # 默认沿用起点方法 m。指定另一方法时也要通过 AST 校验路径并转换声明列号。
        sink_scope = "List(m)"
        if sink_path is not None or sink_decl_line is not None or sink_decl_column is not None:
            if sink_decl_line is None or sink_decl_column is None:
                raise ToolError("INVALID_ARGUMENT", "请同时填写 sink_decl_line 和 sink_decl_column。")
            if sink_path is None:
                sink_path = path
            relative, method, row, col = _method_location(root, sink_path, sink_decl_line, sink_decl_column)
            sink_scope = f"""
                cpg.method.nameExact({json.dumps(method, ensure_ascii=False)}).filter {{ owner =>
                  owner.filename == {json.dumps(relative, ensure_ascii=False)} &&
                    owner.lineNumber.contains({row}) && owner.columnNumber.contains({col})
                }}.take(2).toList
            """
    except ToolError as error:
        return failure(error)

    sink = json.dumps(sink_method, ensure_ascii=False)
    query = f"""
        // 每个节点从自己的语法树找所属方法，不能把整条路径都标成起点文件。
        def describe(n: io.shiftleft.codepropertygraph.generated.nodes.AstNode) = {{
          val info = node(n)
          if (n.lineNumber.isEmpty) info("line") = ujson.Null
          n.inAst.isMethod.headOption match {{
            case Some(owner) =>
              info("path") = owner.filename
              info("method_name") = owner.name
              info("full_name") = owner.fullName
            case None =>
              info("path") = ujson.Null
              info("method_name") = ujson.Null
              info("full_name") = ujson.Null
          }}
          info
        }}
        val sources = {source_query}.take(2).toList
        val owners = {sink_scope}
        val calls = owners.iterator.call.nameExact({sink}).lineNumber({sink_line}).take(2).toList
        val args = calls.iterator.argument({argument_index}).toList
        if (sources.isEmpty) {{
          ujson.Obj("error" -> "{missing_source}")
        }} else if (sources.size > 1) {{
          ujson.Obj("error" -> "AMBIGUOUS_SOURCE")
        }} else if (owners.isEmpty) {{
          ujson.Obj("error" -> "METHOD_NOT_FOUND")
        }} else if (owners.size > 1) {{
          ujson.Obj("error" -> "AMBIGUOUS_METHOD")
        }} else if (calls.size > 1) {{
          ujson.Obj("error" -> "AMBIGUOUS_SINK")
        }} else if (args.isEmpty) {{
          ujson.Obj("error" -> "SINK_NOT_FOUND")
        }} else {{
          // 只调整本次查询的深度。多取一条判断是否截断，保留每条路径的全部节点。
          val local = context.copy(config = context.config.copy(maxCallDepth = {max_depth}))
          val flows = args.iterator.reachableByFlows(sources.iterator)(local).take(21).toList
          val paths = flows.take(20).map(p => ujson.Arr.from(p.elements.map(describe)))
          val endpoint = ujson.Obj("call" -> describe(calls.head), "argument_index" -> {argument_index},
                                   "argument" -> describe(args.head))
          ujson.Obj("source" -> describe(sources.head), "sink" -> endpoint,
                    "paths" -> ujson.Arr.from(paths), "truncated" -> (flows.size > 20))
        }}
    """
    return _query_method(root, path, line, column, query, data_flow=True)


def main() -> None:
    """用 mini-shop 的运费和优惠码演示方法内、跨文件和无传播三种查询。"""
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    root = r"D:\utils\agent\test-shop-project"
    service = "mini-shop/src/main/java/com/example/shop/service/"
    pricing = service + "PricingRules.java"

    print("1. 方法内：商品数量经过减法后传给 expressFee")
    local = analyze_taint(root, pricing, 45, 29, "itemCount", 52, "expressFee", max_depth=0)
    print(json.dumps(local, ensure_ascii=False, indent=2))
    assert local["success"] and local["data"]["paths"]

    print("2. 跨文件：订单中的 getCoupon() 返回值传入 discount，再传给 normalize")
    cross = analyze_taint(
        root, service + "OrderService.java", 59, 35,
        source_call="getCoupon", source_call_line=74,
        sink_path=pricing, sink_decl_line=21, sink_decl_column=29,
        sink_line=22, sink_method="normalize",
    )
    print(json.dumps(cross, ensure_ascii=False, indent=2))
    assert cross["success"] and cross["data"]["paths"]
    steps = cross["data"]["paths"][0]
    assert steps[0]["path"] != steps[-1]["path"] and steps[-1]["path"] == pricing

    print("3. 无传播：商品数量不会传给 normalize 的第二个实参（常量）")
    empty = analyze_taint(root, pricing, 45, 29, "itemCount", 46, "normalize", 2)
    print(json.dumps(empty, ensure_ascii=False, indent=2))
    assert empty["success"] and empty["data"]["paths"] == []


if __name__ == "__main__":
    main()
