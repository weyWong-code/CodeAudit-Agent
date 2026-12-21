"""直接运行本文件，使用真实模型和一个加法工具验证本地 Langfuse 追踪。"""

import os
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langfuse import Langfuse, get_client
from langfuse.langchain import CallbackHandler


@tool
def add_numbers(a: int, b: int) -> int:
    """计算两个整数的和。"""
    return a + b


def verify_trace(client: Langfuse, trace_id: str, root_id: str) -> None:
    """按 Trace ID 回查本地服务，确认两个模型节点和工具节点都已入库。"""
    # flush 只保证 SDK 提交了数据，本地 Worker 处理完之后才能查到记录。
    deadline = time.monotonic() + 30
    while True:
        observations = client.api.observations.get_many(
            trace_id=trace_id, fields="core,basic,io,usage,metrics"
        ).data
        children = [item for item in observations if item.parent_observation_id == root_id]
        models = [item for item in children if item.type == "GENERATION"]
        tools = [item for item in children if item.type == "TOOL" and item.name == "add_numbers"]
        if any(item.id == root_id for item in observations) and len(models) == 2 and len(tools) == 1:
            break
        if time.monotonic() >= deadline:
            found = [(item.type, item.name) for item in observations]
            raise RuntimeError(f"未查到完整的父子链路，当前记录为 {found}")
        time.sleep(1)

    for item in sorted(observations, key=lambda entry: entry.start_time):
        if item.input is None or item.output is None or item.latency is None:
            raise RuntimeError(f"{item.name} 缺少输入、输出或耗时记录。")
        print(f"{item.type} {item.name}，耗时 {item.latency:.3f} 秒，输入输出已记录")
        if item.type == "GENERATION":
            usage = item.usage_details or {}
            if not usage.get("input") or not usage.get("output"):
                raise RuntimeError(f"{item.name} 缺少模型 Token 用量，实际返回 {usage}")
            print(f"  Token 用量：{usage}")


def main() -> None:
    """连接本地 Langfuse，模拟一次模型请求工具、执行工具和模型回答的过程。"""
    load_dotenv(Path(__file__).with_name(".env"))
    base_url = os.getenv("LANGFUSE_BASE_URL", "")
    if urlparse(base_url).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("请将 LANGFUSE_BASE_URL 配置为本地 Langfuse 地址。")

    client = get_client()
    if not client.auth_check():
        raise RuntimeError("Langfuse 鉴权失败，请检查本地服务地址和项目密钥。")
    print(f"Langfuse 连接及鉴权成功：{base_url}")

    model = init_chat_model(
        model=os.getenv("MODEL_ID") or os.environ["MODEL"],
        model_provider="openai",
        api_key=os.environ["API_KEY"],
        base_url=os.environ["BASE_URL"],
        max_retries=0,
        timeout=30,
    )
    model_with_tools = model.bind_tools([add_numbers])
    question = "请调用一次 add_numbers 工具计算 17 加 25，收到工具结果后只回答数字。"
    messages = [HumanMessage(content=question)]

    # 只手动创建任务根节点，三个子节点均由 LangChain 回调自动生成。
    try:
        with client.start_as_current_observation(name="CodeAudit-Langfuse-Test", as_type="agent", input=question) as root:
            trace_id = root.trace_id
            print("Trace ID：", trace_id)
            print("查看链路：", client.get_trace_url(trace_id=trace_id))
            handler = CallbackHandler()
            config = {"callbacks": [handler]}

            response = model_with_tools.invoke(messages, config=config)
            print("首次模型调用：", response.tool_calls)
            if len(response.tool_calls) != 1 or response.tool_calls[0]["name"] != "add_numbers":
                raise RuntimeError("模型没有按预期请求一次 add_numbers。")
            messages.append(response)

            call = response.tool_calls[0]
            result = add_numbers.invoke(call["args"], config=config)
            print("工具执行结果：", result)
            messages.append(ToolMessage(content=str(result), tool_call_id=call["id"], name=call["name"]))

            answer = model.invoke(messages, config=config)
            print("第二次模型调用：", answer.text)
            root.update(output=answer.text)
            if result != 42 or answer.text.strip() != "42":
                raise RuntimeError("工具结果或模型最终回答与预期的 42 不符。")
    finally:
        # 根节点退出后再提交，避免独立脚本结束时丢失最后一条记录。
        client.flush()

    verify_trace(client, trace_id, root.id)
    print("验证通过，同一条 Trace 包含两次模型调用和一次工具调用。")


if __name__ == "__main__":
    main()
