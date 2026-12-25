"""ScannerAgent 的源码质量扫描入口，复用公共工具分析代码可维护性。"""

import json
import os
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 兼容 PyCharm 直接运行本文件。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from harness.context_management import record_model_usage
from tools.lsp import close_servers
from tools.static_analysis.scanner_registry import build_scanner_tools

load_dotenv(REPO_ROOT / ".env")

DEFAULT_MAX_ROUNDS = 20
DEFAULT_TASK = "调用数据流分析工具，分析一下OrderService.java文件"
SYSTEM_PROMPT = """
你是 ScannerAgent，负责 Java 项目的源码分析与安全评估。

你可以使用以下类型的工具：
- 文件系统工具：获取项目结构、搜索和读取源码。
- AST 工具：分析代码语法结构和符号信息。
- LSP 工具：查询符号定义、引用和实现关系。
- 调用图分析工具：分析方法之间的上下游调用关系。
- 控制流分析工具：分析方法的执行路径和分支结构。
- 数据流分析工具：分析变量之间的数据依赖关系。
- 污点分析工具：分析指定起点与终点之间的数据传播关系。

根据用户任务自主选择合适的工具，不要求固定调用顺序，
也不要求每次使用全部工具。

分析结论必须基于实际源码和工具返回的证据。
引用代码时提供相对路径、方法名称和行号。
区分已获取的证据、推测和无法确认的信息。
数据传播路径不等于漏洞成立。

信息足够后直接用中文回答，避免无意义的重复调用。
"""


def scan_project(
    root: str | Path,
    task: str = DEFAULT_TASK,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
) -> str:
    """在指定项目上运行质量扫描，返回模型的最终回答或明确的未完成原因。"""
    if max_rounds < 1:
        raise ValueError("max_rounds 至少为 1。")

    started = time.perf_counter()
    totals: dict[str, int] = {}
    try:
        try:
            model = init_chat_model(
                model=os.getenv("MODEL_ID") or os.getenv("MODEL"),
                model_provider="openai",
                api_key=os.getenv("API_KEY"),
                base_url=os.getenv("BASE_URL"),
                max_retries=0,
            )
            tools = build_scanner_tools(root)
            model_with_tools = model.bind_tools(tools)
            tools_by_name = {tool.name: tool for tool in tools}
        except Exception as error:
            print(f"初始化失败：{error}")
            return f"任务未完成：初始化失败，{error}"

        messages: list[BaseMessage] = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=task)]
        for round_number in range(1, max_rounds + 1):
            print(f"\n--- 第 {round_number} 轮开始执行 ---")
            model_started = time.perf_counter()
            try:
                response: AIMessage = model_with_tools.invoke(messages)
            except Exception as error:
                print(f"模型调用失败：{error}")
                return f"任务未完成：模型调用失败，{error}"
            finally:
                print(f"第 {round_number} 轮模型耗时：{time.perf_counter() - model_started:.3f} 秒")

            # 保留模型原始消息，工具调用 ID 也随这条消息进入历史。
            messages.append(response)
            print(f"第 {round_number} 轮模型响应：{response.text}")
            record_model_usage(response, totals)
            usage = response.usage_metadata or {}
            print(
                f"第 {round_number} 轮 Token：输入 {usage.get('input_tokens', '未知')}，"
                f"输出 {usage.get('output_tokens', '未知')}，总计 {usage.get('total_tokens', '未知')}"
            )
            if not response.tool_calls:
                print(f"--- 第 {round_number} 轮执行结束 ---")
                return response.text

            # 同一轮可以有多个调用。每次都返回一条对应的 ToolMessage，包括出错的调用。
            for call in response.tool_calls:
                name = call["name"]
                args = call["args"]
                print(f"工具名称：{name}，调用 ID：{call['id']}")
                print("工具参数：", args)
                tool_started = time.perf_counter()
                try:
                    selected = tools_by_name.get(name)
                    if selected is None:
                        raise ValueError(f"未注册的工具：{name}")
                    result = selected.invoke(args)
                except Exception as error:
                    result = {"success": False, "data": None, "error": {"message": str(error)}, "meta": {}}

                print(f"工具 {name} 耗时：{time.perf_counter() - tool_started:.3f} 秒")
                content = json.dumps(result, ensure_ascii=False)
                print("工具结果：", content)
                messages.append(ToolMessage(content=content, name=name, tool_call_id=call["id"]))
            print(f"--- 第 {round_number} 轮执行结束 ---")

        reason = f"已达到 {max_rounds} 轮上限，模型尚未给出最终回答。"
        print(f"终止原因：{reason}")
        return f"任务未完成：{reason}"
    finally:
        print(
            f"累计 Token：输入 {totals.get('input', '未知')}，输出 {totals.get('output', '未知')}，"
            f"总计 {totals.get('total', '未知')}"
        )
        if totals.get("missing_calls"):
            print("部分模型响应缺少 Token 数据，累计值仅包含已知用量。")
        print(f"任务总耗时：{time.perf_counter() - started:.3f} 秒")


class ScannerAgent:
    def run(
        self,
        root: str | Path | None = None,
        task: str = DEFAULT_TASK,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
    ) -> str:
        """传入项目目录启动扫描，保留现有工作流的无参模拟入口。"""
        if root is None:
            return "源码质量扫描智能体：模拟完成"
        return scan_project(root, task, max_rounds)


def main() -> None:
    """PyCharm 本地调试入口，可直接修改测试项目和问题。"""
    root = Path(r"D:\utils\agent\test-shop-project")
    try:
        answer = ScannerAgent().run(root, DEFAULT_TASK)
        print("\n最终回答：", answer)
    finally:
        # 独立调试结束时释放本项目可能启动的 Java 语言服务器。
        if root.is_dir():
            close_servers(root)


if __name__ == "__main__":
    main()
