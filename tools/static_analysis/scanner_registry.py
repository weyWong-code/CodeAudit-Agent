"""ScannerAgent 的工具注册入口，复用公共注册中心的工具。"""

from pathlib import Path

# 兼容 PyCharm 直接运行本文件。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from langchain_core.tools import BaseTool, tool

from tools.filesystem.common import ToolResult, project_root
from tools.registry import build_tools

from tools.static_analysis.analyze_call_graph import (
    analyze_call_graph as query_call_graph,
)
from tools.static_analysis.analyze_control_flow import (
    analyze_control_flow as query_control_flow,
)
from tools.static_analysis.analyze_data_flow import (
    analyze_data_flow as query_data_flow,
)
from tools.static_analysis.analyze_taint import (
    analyze_taint as query_taint,
)
from harness.rules import (
    discover_rules,
    load_rules as read_rules,
)

SKILL_GROUP = "scanner"
def build_scanner_tools(root: str | Path) -> list[BaseTool]:
    """根据项目根目录构建 ScannerAgent 的工具列表，无需初始化模型。"""

    authorized_root = project_root(root)

    # 复用公共注册中心的17个工具
    tools = build_tools(authorized_root, skill_group=SKILL_GROUP)

    # 复用所有规则
    rules = discover_rules()

    # ==========================================================
    # 1. 调用图分析
    # ==========================================================

    @tool(parse_docstring=True)
    def analyze_call_graph(
        path: str,
        line: int,
        column: int,
        direction: str = "both",
        depth: int | None = None,
        include_external: bool = False,
    ) -> ToolResult:
        """调用图分析：获取指定方法或构造方法的上下游调用关系，
        支持跨方法、跨文件、多层调用追踪。

        适用于追踪外部入口、业务调用链、危险操作的上游调用者及影响范围。
        默认只分析项目内部方法，可选择展示外部方法，但不深入其内部。

        查询位置必须指向方法声明名称，若只有调用位置，可先使用
        find_definition 定位声明。

        仅提供静态调用关系，不代表实际执行顺序，未找到调用关系
        不代表不存在调用关系。

        Args:
            path: 方法声明所在的 Java 文件路径，相对于项目根目录。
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
        return query_call_graph(
            root=authorized_root,
            path=path,
            line=line,
            column=column,
            direction=direction,
            depth=depth,
            include_external=include_external,
        )

    # ==========================================================
    # 2. 控制流分析
    # ==========================================================

    @tool(parse_docstring=True)
    def analyze_control_flow(
        path: str,
        line: int,
        column: int,
    ) -> ToolResult:
        """控制流分析：获取指定方法内部的控制流图（CFG），
        分析从方法入口到出口可能经过的分支、循环、异常及返回路径。

        当需要分析条件判断、安全校验、权限检查是否可能被绕过，
        或危险操作是否存在可达路径时，可调用本工具。

        仅提供静态控制流证据，不保证路径在运行时实际可达，
        不直接判定漏洞是否成立。

        Args:
            path: Java 源文件相对路径。
            line: 方法或构造方法声明名称所在行，从 1 开始。
            column: 名称所在列，从 0 开始按 UTF-8 字节计数。

        Returns:
            data.target 是方法声明。从 entry 开始按 nodes 中的 next 编号追踪路径。
            多个后继表示分支，回到已有节点可能形成循环。exit 是方法出口编号。
            最多展示 200 个节点。meta.truncated 为真时，部分后继可能未展示。
        """
        return query_control_flow(
            root=authorized_root,
            path=path,
            line=line,
            column=column,
        )

    # ==========================================================
    # 3. 数据流分析
    # ==========================================================

    @tool(parse_docstring=True)
    def analyze_data_flow(
        path: str,
        line: int,
        column: int,
    ) -> ToolResult:
        """数据流分析：获取指定方法内部的数据依赖关系图，
        用于追踪数据来源、变量赋值、参数传递、数据转换及最终流向。

        当需要分析危险操作的参数来源、变量传播关系或数据处理过程时，
        可调用本工具，支持根据数据依赖关系进行正向和反向追踪。

        仅提供静态数据依赖证据，不判断实际执行顺序或漏洞是否成立。

        Args:
            path: Java 源文件相对路径。
            line: 方法或构造方法声明名称所在行，从 1 开始。
            column: 名称所在列，从 0 开始按 UTF-8 字节计数。

        Returns:
            data.target 是目标方法，nodes 记录节点编号、类型、代码和可用行号。
            edges 中的 from 和 to 指向节点编号，value 是 Joern 标记的变量或表达式。
            顺着边可以追踪数据依赖，不能据此确定实际执行顺序或运行时的值。
            最多返回 100 条依赖关系，超出时 meta.truncated 为真。
        """
        return query_data_flow(
            root=authorized_root,
            path=path,
            line=line,
            column=column,
        )

    # ==========================================================
    # 4. 污点分析
    # ==========================================================

    @tool(parse_docstring=True)
    def analyze_taint(
        path: str,
        line: int,
        column: int,
        source_parameter: str | None = None,
        sink_line: int | None = None,
        sink_method: str | None = None,
        argument_index: int = 1,
        *,
        source_call: str | None = None,
        source_call_line: int | None = None,
        sink_path: str | None = None,
        sink_decl_line: int | None = None,
        sink_decl_column: int | None = None,
        max_depth: int = 4,
    ) -> ToolResult:
        """污点分析：追踪指定 Source 到 Sink 的数据传播路径，辅助分析
        SQL 注入、命令注入、路径穿越、XSS 等漏洞。

        支持方法形参或调用返回值作为 Source，指定调用实参作为 Sink，
        支持方法内部、跨方法及跨文件传播分析。

        仅提供静态数据传播证据，不判断安全校验是否有效、运行时是否可达
        或漏洞是否成立。

        Args:
            path: 起点所在的 Java 文件，相对于项目根目录。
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
        return query_taint(
            root=authorized_root,
            path=path,
            line=line,
            column=column,
            source_parameter=source_parameter,
            sink_line=sink_line,
            sink_method=sink_method,
            argument_index=argument_index,
            source_call=source_call,
            source_call_line=source_call_line,
            sink_path=sink_path,
            sink_decl_line=sink_decl_line,
            sink_decl_column=sink_decl_column,
            max_depth=max_depth,
        )


    # ==========================================================
    # 5. 规则加载
    # ==========================================================

    @tool(parse_docstring=True)
    def load_rules(rule_name: str) -> ToolResult:
        """按名称加载安全规则文档，获取该领域的问题判定条件、证据要求和误报说明。

        分析到某个安全领域的代码时调用，给出该领域的结论前应先加载。
        规则内容仍在上下文中时无需重复加载。

        规则只用于辅助判断。规则适用不代表存在漏洞，规则未列出的风险也应记录。

        返回的 data.name 是规则名称，data.content 是规则文档的 YAML 原文。
        失败时 error 提供错误码和原因。

        Args:
            rule_name: 规则文档索引中列出的名称，不带 .yaml 后缀。
        """
        return read_rules(rule_name, rules)

    # 追加4个静态分析工具 + 规则
    tools.extend([
        analyze_call_graph,
        analyze_control_flow,
        analyze_data_flow,
        analyze_taint,
        load_rules,
    ])

    return tools


def main() -> None:
    """打印已注册工具的数量、名称、描述和参数，不调用模型或工具。"""
    import json

    root = Path(__file__).resolve().parents[2]

    tools = build_scanner_tools(root)

    print(f"注册工具总数：{len(tools)}")

    tools_by_name = {}

    for index, item in enumerate(tools, start=1):
        tools_by_name[item.name] = item

        schema = item.tool_call_schema.model_json_schema()

        print(f"\n{index}. 工具名称：{item.name}")
        print(f"工具描述：{item.description}")
        print("参数 Schema：")
        print(json.dumps(schema, ensure_ascii=False, indent=2))

        # 验证所有工具均未向模型暴露 root
        assert "root" not in schema["properties"], (
            f"{item.name} 暴露了 root 参数"
        )

    # 验证工具数量和名称是否重复
    assert len(tools) == 21, "工具注册数量不正确"
    assert len(tools_by_name) == len(tools), "存在重复工具名称"

    # 验证4个新增工具的参数是否完整
    expected_parameters = {
        "analyze_call_graph": {
            "path", "line", "column",
            "direction", "depth", "include_external",
        },
        "analyze_control_flow": {
            "path", "line", "column",
        },
        "analyze_data_flow": {
            "path", "line", "column",
        },
        "analyze_taint": {
            "path", "line", "column",
            "source_parameter", "sink_line", "sink_method",
            "argument_index", "source_call", "source_call_line",
            "sink_path", "sink_decl_line", "sink_decl_column",
            "max_depth",
        },
    }

    for name, expected in expected_parameters.items():
        assert name in tools_by_name, f"缺少工具：{name}"

        schema = tools_by_name[name].tool_call_schema.model_json_schema()

        assert set(schema["properties"]) == expected, (
            f"{name} 参数注册不完整"
        )

    print("\n" + "=" * 60)
    print("工具注册验证通过。")
    print("公共工具：17 个")
    print("静态分析工具：4 个")
    print(f"工具总数：{len(tools)} 个")
    print("所有工具均未暴露 root 参数。")
    print("=" * 60)


if __name__ == "__main__":
    main()