"""使用只读工具理解代码项目的 AnalyzerAgent。"""

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 直接在 PyCharm 运行本文件时，也能导入项目中的 tools 包。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from tools.registry import build_tools

# 模型配置放在文件顶部，开始分析时再创建客户端。
load_dotenv(REPO_ROOT / ".env")

SYSTEM_PROMPT="""
你是一名专业的代码项目分析智能体（AnalyzerAgent）。

你的职责是在正式代码安全审计之前，充分理解目标代码项目，
为后续漏洞扫描智能体提供准确的项目背景
"""
DEFAULT_TASK = "请用中文概括项目的目录结构、技术栈和主要业务流程。"
DEFAULT_MAX_ROUNDS = 20



def analyze_project(root: str | Path, task: str = DEFAULT_TASK, max_rounds: int = DEFAULT_MAX_ROUNDS) -> str:
    """在 root 范围内完成项目理解任务，最多调用模型 max_rounds 次，返回最终回答或轮数提示。"""
    if max_rounds < 1:
        raise ValueError("max_rounds 至少为 1。")

    tools = build_tools(root)
    tools_by_name = {}
    for tool in tools:
        tools_by_name[tool.name] = tool

    model = init_chat_model(
        model=os.getenv("MODEL_ID") or os.getenv("MODEL"),
        model_provider="openai",
        api_key=os.getenv("API_KEY"),
        base_url=os.getenv("BASE_URL"),
    )
    model_with_tools = model.bind_tools(tools)

    messages = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=task)]
    for round_number in range(1, max_rounds + 1):
        # 保留模型的原始 AIMessage，下一轮需要对照其中的工具调用编号。
        response: AIMessage = model_with_tools.invoke(messages)
        messages.append(response)
        print(f"\n第 {round_number} 轮模型响应：", response.content)

        tool_calls = response.tool_calls
        if not tool_calls:
            return response.text

        for tool_call in tool_calls:
            tool_name = tool_call["name"]
            tool_args = tool_call["args"]
            call_id = tool_call["id"]
            if not call_id:
                raise ValueError(f"模型请求调用 {tool_name} 时缺少工具调用编号。")
            print("工具名称：", tool_name)
            print("工具参数：", tool_args)

            # 同一轮的工具按返回顺序执行，一个工具出错也会向模型回报结果。
            try:
                selected_tool = tools_by_name.get(tool_name)
                if selected_tool is None:
                    raise ValueError(f"工具 {tool_name} 未注册。")
                tool_result = selected_tool.invoke(tool_args)
            except Exception as error:
                tool_result = {"success": False, "error": str(error)}

            result_json = json.dumps(tool_result, ensure_ascii=False)
            print("工具结果：", result_json)

            # 每个 ToolMessage 都使用原调用的 id，模型才能把结果和对应的请求配对。
            tool_message = ToolMessage(content=result_json, tool_call_id=call_id, name=tool_name)
            messages.append(tool_message)

    return f"已达到 {max_rounds} 轮上限，模型尚未给出最终回答。"


class AnalyzerAgent:
    def run(
        self,
        root: str | Path | None = None,
        task: str = DEFAULT_TASK,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
    ) -> str:
        """指定项目根目录时执行分析，无参调用供现有工作流继续使用。"""
        if root is None:
            return "项目分析智能体：模拟完成"
        return analyze_project(root, task, max_rounds)


if __name__ == "__main__":
    from tools.lsp import close_servers

    # 调试自己的项目时，替换这个示例目录。
    # root = REPO_ROOT / "examples" / "lsp" / "java_project"
    root = Path(r"D:\utils\agent\test-shop-project")
    try:
        answer = analyze_project(root)
        print("\n最终回答：", answer)
    finally:
        close_servers(root)
