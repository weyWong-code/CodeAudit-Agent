"""解析代码文件，返回完整语法树（每个节点，包括标点符号）。"""

import logging
from pathlib import Path

from tools.filesystem.common import ToolError, ToolResult, failure, success
from .parser import file_info, parse_source

logger = logging.getLogger(__name__)
"""
parse_ast —— 把代码"翻译"成一棵树
打个比方:你拿到一篇文章,如果只是把它当成一串字符,你分不清哪是标题、哪是段落、哪是引用。
但如果有人帮你标注好"这是标题,这是第一段,这段里引用了另一句话",文章的结构就一目了然了。

parse_ast 做的就是这件事,但对象是代码:它把一个 .java 文件的源码解析成一棵树状结构,
树上每个节点代表代码里的一个结构单元——"这是一个类""这是一个方法声明""这是一个 if 判断"。这是后面两个工具能工作的基础,
没有这棵树,就没法精确提取和查询。
"""

def parse_ast(root: str | Path, path: str) -> ToolResult:
    """解析 root 内的 path，返回包含父子编号、节点类型和位置的完整语法树。"""
    logger.info("执行 parse_ast")
    try:
        relative_path, language, _, tree = parse_source(root, path)
        nodes = []
        pending = [(tree.root_node, None, None)]
        while pending:
            node, parent_id, field_name = pending.pop()
            # 节点只保留类型、行号和层级信息，减少重复字段带来的 Token 消耗。
            # id 与 parent_id 已能恢复父子关系，无需再维护 children 列表。
            item = {
                "node_type": node.type,
                "start_line": node.start_point.row + 1,
                "end_line": node.end_point.row + 1,
                "id": len(nodes),
                "parent_id": parent_id,
            }
            if field_name is not None:
                item["field_name"] = field_name
            nodes.append(item)
            # children 包含标点等匿名节点，保留完整语法结构。
            children = node.children
            for index in range(len(children) - 1, -1, -1):
                pending.append((children[index], item["id"], node.field_name_for_child(index)))
        data = file_info(relative_path, language, tree)
        data["root_id"] = 0
        data["nodes"] = nodes
        # 节点表天然较大，完整返回；源码大小继续遵循公共 read_text 的限制。
        return success(data, max_output_chars=None)
    except (OSError, ValueError, TypeError, ToolError) as error:
        return failure(error)

# if __name__ == "__main__":
#     import json
#
#     root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
#     target_file = r"src\main\java\c83\Test.java"
#
#     def show(title, result):
#         print(f"\n{'='*20} {title} {'='*20}")
#         print(json.dumps(result, ensure_ascii=False, indent=2))  # 树可能很大,先截断看个大概
#         # 不要截断,直接看节点总数,确认数据是完整的
#         # print(f"总节点数: {len(result['data']['nodes'])}")
#
#     # 场景1:正常解析一个文件
#     result = parse_ast(root, target_file)
#     show("解析Main", result)

if __name__ == "__main__":

    root = r"D:\utils\agent\deepagents-full-test\C83-api-java"
    path = r"src\main\java\c83\Test.java"

    relative_path, language, source, tree = parse_source(root, path)

    # 查看原生 Tree 对象
    print(tree)

    # 查看原生语法树结构
    print(tree.root_node)

    # 获取根节点
    node = tree.root_node

    print("节点类型：", node.type)
    print("节点源码：", node.text.decode("utf-8"))
    print("子节点：", node.children)
    print("子节点数量：", node.child_count)

    # 遍历直接子节点
    for child in node.children:
        print(child.type, child.text.decode("utf-8"))
