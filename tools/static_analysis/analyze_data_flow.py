"""查看 Java 方法中参数、变量、表达式和返回值之间的数据依赖。"""

import json
from pathlib import Path

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.filesystem.common import ToolResult
from tools.static_analysis.analyze_control_flow import _query_method


def analyze_data_flow(root: str | Path, path: str, line: int, column: int) -> ToolResult:
    """数据流分析：获取指定方法内部的数据依赖关系图，
    用于追踪数据来源、变量赋值、参数传递、数据转换及最终流向。

    当需要分析危险操作的参数来源、变量传播关系或数据处理过程时，
    可调用本工具，支持根据数据依赖关系进行正向和反向追踪。

    仅提供静态数据依赖证据，不判断实际执行顺序或漏洞是否成立。

    Args:
        root: 授权项目根目录，对应 Joern 容器的 /project。
        path: Java 源文件相对路径。
        line: 方法或构造方法声明名称所在行，从 1 开始。
        column: 名称所在列，从 0 开始按 UTF-8 字节计数。

    Returns:
        data.target 是目标方法，nodes 记录节点编号、类型、代码和可用行号。
        edges 中的 from 和 to 指向节点编号，value 是 Joern 标记的变量或表达式。
        顺着边可以追踪数据依赖，不能据此确定实际执行顺序或运行时的值。
        最多返回 100 条依赖关系，超出时 meta.truncated 为真。
    """
    # REACHING_DEF 连接数据的定义和使用位置。只保留本方法内的关系，
    # 排除方法入口的占位边，以及 Joern 为参数输出和方法退出补出的依赖。
    query = """
        val members = (m.cfgNode ++ m.parameter ++ Iterator(m.methodReturn)).toList
        val ids = members.map(_.id).toSet
        val edges = members.iterator.flatMap(_.outE("REACHING_DEF")).filter { e =>
          ids.contains(e.dst.id) && e.dst.label != "METHOD_PARAMETER_OUT" &&
            (e.dst.label != "METHOD_RETURN" || e.src.label == "RETURN")
        }.take(101).toList

        val used = scala.collection.mutable.Set.empty[Long]
        val rows = ujson.Arr()
        edges.take(100).foreach { e =>
          used += e.src.id
          used += e.dst.id
          rows.arr += ujson.Obj("from" -> e.src.id.toString, "to" -> e.dst.id.toString,
                                "value" -> e.property.toString)
        }
        val nodes = members.filter(n => used.contains(n.id)).map(node)
        ujson.Obj("nodes" -> ujson.Arr.from(nodes), "edges" -> rows, "truncated" -> (edges.size > 100))
    """
    return _query_method(root, path, line, column, query, data_flow=True)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    root = r"D:\utils\agent\test-shop-project"
    path = "mini-shop/src/main/java/com/example/shop/service/ProductService.java"
    result = analyze_data_flow(root, path, 28, 19)
    print(json.dumps(result, ensure_ascii=False, indent=2))
