"""使用只读工具理解代码项目的 AnalyzerAgent。"""

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]

# 直接在 PyCharm 运行本文件时，也能导入项目中的 tools 包。
if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool

from harness.context_management import (
    compact_context,
    estimate_context_tokens,
    estimate_tools_tokens,
    prepare_tool_result,
    record_model_usage,
    trim_message_history,
)
from tools.registry import build_tools

# 模型配置放在文件顶部，开始分析时再创建客户端。
load_dotenv(REPO_ROOT / ".env")

SYSTEM_PROMPT="""
你是一名专业的代码项目分析智能体（AnalyzerAgent）。
你的职责是在正式代码安全审计之前，充分理解目标代码项目，为后续漏洞扫描智能体提供准确的项目背景
工具结果可能被裁剪。预览不足时，根据 meta.context_trim.archive_id 调用 read_archive 分段读取原始结果。
名为 context_summary 的消息保存先前分析的摘要，可按其中的归档编号调用 read_archive 核对证据。
"""
# DEFAULT_TASK = ("分析项目的service相关实现类,"
#                 "如果你觉得拿到的信息不够，拿到 archive_id 后，这种信息不够的情况必须调用read_archive代替read_file工具读取完整文件。"
#                 "如果你觉得信息足够，就不用调用read_archive获取归档内容了，"
#                 "代码中的重复逻辑也要读取，不能忽略")

DEFAULT_TASK = """
这是一次 L2 历史归档测试。每轮只允许发出一条工具调用。
收到本轮工具结果后，再执行下一步。完成回读前不要给最终答案。

前 6 轮依次用 read_file 读取以下文件，每轮只读一个文件的第 1–2 行：
1. mini-shop/pom.xml
2. mini-shop/src/main/resources/application.yml
3. mini-shop/src/main/java/com/example/shop/MiniShopApplication.java
4. mini-shop/src/main/java/com/example/shop/controller/OrderController.java
5. mini-shop/src/main/java/com/example/shop/service/OrderService.java
6. mini-shop/src/main/java/com/example/shop/model/Order.java

第 7 轮，从 L2 归档索引找到读取 pom.xml 的那一轮。
使用索引中实际提供的 history_ 编号调用 read_archive，offset=0。
如果第一页还没看到原来的 read_file 结果，就按 next_offset 续读。
不要重新用 read_file 读取 pom.xml。

最后告诉我使用了哪个 history_ 编号，以及归档中 pom.xml 的第 2 行是什么。
"""

# 超时限制
DEFAULT_MAX_ROUNDS = 20
DEFAULT_MAX_TOTAL_TOKENS = 350000
DEFAULT_MAX_EXECUTION_TIME = 300
MAX_MODEL_RETRIES = 2
MODEL_RETRY_DELAY = 2
MAX_TOOL_RESULT_CHARS = 10000

HOOKS: dict[str, list[Callable[..., ToolMessage | None]]] = {
    "PreToolUse": [],
    "PostToolUse": [],
}

def register_hook(event: str, hook: Callable[..., ToolMessage | None]) -> None:
    """把钩子加入指定事件，触发时按注册顺序调用。"""
    if event not in HOOKS:
        raise ValueError(f"不支持的 Hook 事件：{event}")
    HOOKS[event].append(hook)


def check_permission(tool_name: str, tools_by_name: dict[str, BaseTool]) -> bool:
    """只有已注册的工具可以执行，工具字典就是本次运行的白名单。"""
    return tool_name in tools_by_name


def before_tool_use(
    tool_name: str, call_id: str, tools_by_name: dict[str, BaseTool]
) -> ToolMessage | None:
    """执行前检查权限。允许时返回 None，拒绝时返回给模型的错误消息。"""
    if check_permission(tool_name, tools_by_name):
        print(f"[Hook:PreToolUse] {tool_name}（调用 ID：{call_id}）权限检查通过")
        return None

    print(f"[Hook:PreToolUse] {tool_name}（调用 ID：{call_id}）权限拒绝")
    error_result = {
        "success": False,
        "data": None,
        "error": {"code": "TOOL_NOT_ALLOWED", "message": f"工具 {tool_name} 未注册，无法执行。"},
        "meta": {},
    }
    content = json.dumps(error_result, ensure_ascii=False)
    return ToolMessage(content=content, tool_call_id=call_id, name=tool_name, status="error")


def after_tool_use(tool_name: str, call_id: str, success: bool) -> None:
    """工具执行后记录调用编号和执行状态。"""
    status = "成功" if success else "失败"
    print(f"[Hook:PostToolUse] {tool_name}（调用 ID：{call_id}）执行{status}")


# 先注册，进入 Agent Loop 后再按事件触发。
register_hook("PreToolUse", before_tool_use)
register_hook("PostToolUse", after_tool_use)


def analyze_project(
    root: str | Path,
    task: str = DEFAULT_TASK,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    max_execution_time: float = DEFAULT_MAX_EXECUTION_TIME,
) -> str:
    """在项目内分析代码，受轮数、累计 Token 和执行秒数限制，返回最终回答或未完成原因。"""
    # 总耗时从开始准备工具和模型算起，Token 只累计模型实际返回的数值。
    task_started_at = time.perf_counter()
    usage_totals: dict[str, int] = {}

    try:
        if max_rounds < 1:
            raise ValueError("max_rounds 至少为 1。")
        if max_total_tokens < 1 or not 0 < max_execution_time < float("inf"):
            raise ValueError("max_total_tokens 至少为 1，max_execution_time 必须是有限的正数。")
        deadline = task_started_at + max_execution_time

        # 每次分析使用独立编号，实际写入归档时才创建目录。
        task_dir = REPO_ROOT / ".runtime" / uuid4().hex
        # 获取所有工具
        tools = build_tools(root, task_dir=task_dir, archive_result_max_chars=MAX_TOOL_RESULT_CHARS)
        tools_by_name = {}
        for tool in tools:
            tools_by_name[tool.name] = tool

        try:
            # 关闭客户端内置重试，每次失败只由下面的循环决定是否重试。
            model = init_chat_model(
                model=os.getenv("MODEL_ID") or os.getenv("MODEL"),
                model_provider="openai",
                api_key=os.getenv("API_KEY"),
                base_url=os.getenv("BASE_URL"),
                max_retries=0,
            )
            model_with_tools = model.bind_tools(tools)
        except Exception as error:
            reason = f"模型初始化失败：{error}"
            print(f"终止原因：{reason}")
            return f"任务未完成：{reason}"

        messages: list[BaseMessage] = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=task)]
        archive_index: list[str] = []
        model_context_window = int(os.getenv("MODEL_CONTEXT_WINDOW", "128000"))
        compact_ratio = float(os.getenv("CONTEXT_COMPACT_RATIO", "0.7"))
        compact_threshold = int(model_context_window * compact_ratio) #上下文的70%做为压缩的阈值
        # 工具 Schema 在本次任务中固定，只估算一次。
        tools_schema_tokens = estimate_tools_tokens(tools, model)

        # ===开启Agent Loop循环
        # ①最大20轮数限制
        for round_number in range(1, max_rounds + 1):
            # L2消息层面裁剪
            if time.perf_counter() < deadline:
                messages = trim_message_history(messages, task_dir, archive_index)

            # L3语义层面压缩
            if time.perf_counter() < deadline:
                message_tokens = estimate_context_tokens(messages, model)
                context_tokens = message_tokens + tools_schema_tokens

                # L3 决定是否更新历史与摘要。未提交时继续用原请求。
                if context_tokens >= compact_threshold:
                    messages = compact_context(
                        messages, task_dir, archive_index, model,
                        message_tokens=message_tokens, deadline=deadline,
                        usage_totals=usage_totals,
                    )

                    # ② 检查主模型与摘要模型的累计用量。
                    total_tokens = usage_totals.get("total", 0)
                    if total_tokens >= max_total_tokens:
                        reason = f"已达到 {max_total_tokens} Token 上限（已知用量 {total_tokens}）。"
                        print(f"终止原因：{reason}")
                        return f"任务未完成：{reason}"

            # 同一轮内使用同一组消息重试，模型耗时包含重试和等待。
            model_started_at = time.perf_counter()
            try:
                # 模型调用
                for attempt in range(1, MAX_MODEL_RETRIES + 2):
                    remaining_time = deadline - time.perf_counter()
                    # ③ 最长耗时30秒限制-----）
                    if remaining_time <= 0:
                        reason = f"已达到 {max_execution_time:g} 秒运行时间上限。"
                        print(f"终止原因：{reason}")
                        return f"任务未完成：{reason}"

                    try:
                        response: AIMessage = model_with_tools.invoke(messages, timeout=remaining_time)
                        break
                    except Exception as error:
                        # OpenAI 兼容服务可能同时返回 HTTP 状态和业务错误码。
                        status = getattr(error, "status_code", None)
                        code = getattr(error, "code", None)
                        error_detail = str(error) or type(error).__name__
                        if status in (400, 401, 403, 404, 422) or code in (
                            "invalid_api_key", "model_not_found", "invalid_request_error", "invalid_parameter",
                        ):
                            reason = f"模型请求失败，无法重试：{error_detail}"
                        elif attempt > MAX_MODEL_RETRIES:
                            reason = f"模型调用失败，已用完 {MAX_MODEL_RETRIES} 次重试：{error_detail}"
                        elif deadline - time.perf_counter() <= MODEL_RETRY_DELAY:
                            reason = f"剩余运行时间不足以等待重试：{error_detail}"
                        else:
                            print(
                                f"第 {round_number} 轮模型调用失败：{error_detail}。"
                                f"{MODEL_RETRY_DELAY} 秒后进行第 {attempt}/{MAX_MODEL_RETRIES} 次重试。"
                            )
                            time.sleep(MODEL_RETRY_DELAY)
                            continue

                        print(f"终止原因：{reason}")
                        return f"任务未完成：{reason}"
            finally:
                model_elapsed = time.perf_counter() - model_started_at
                print(f"第 {round_number} 轮模型耗时：{model_elapsed:.3f} 秒")

            # 保留模型的原始 AIMessage，下一轮需要对照其中的工具调用编号。
            messages.append(response)
            print(f"\n第 {round_number} 轮模型响应：", response.content)

            # 模型没有返回的用量显示为未知，真实的 0 Token 仍然照常统计。
            record_model_usage(response, usage_totals)
            usage = response.usage_metadata or {}
            input_tokens = usage.get("input_tokens")
            output_tokens = usage.get("output_tokens")
            round_total_tokens = usage.get("total_tokens")
            print(
                f"第 {round_number} 轮 Token："
                f"输入 {input_tokens if input_tokens is not None else '未知'}，"
                f"输出 {output_tokens if output_tokens is not None else '未知'}，"
                f"总计 {round_total_tokens if round_total_tokens is not None else '未知'}"
            )

            tool_calls = response.tool_calls
            if not tool_calls:
                return response.text

            # 主任务-② 检查主模型与摘要模型的累计用量。
            total_tokens = usage_totals.get("total", 0)
            if total_tokens >= max_total_tokens:
                reason = f"已达到 {max_total_tokens} Token 上限（已知用量 {total_tokens}）。"
                print(f"终止原因：{reason}")
                return f"任务未完成：{reason}"
            if round_number == max_rounds:
                break

            # 执行工具过程
            for tool_call in tool_calls:
                tool_name = tool_call["name"]
                tool_args = tool_call["args"]
                call_id = tool_call["id"]
                if not call_id:
                    raise ValueError(f"模型请求调用 {tool_name} 时缺少工具调用编号。")
                print("工具名称：", tool_name)
                print("工具参数：", tool_args)

                # 任一执行前钩子返回拒绝消息，就跳过后续钩子和工具执行。
                denied_message = None
                for hook in HOOKS["PreToolUse"]:
                    denied_message = hook(tool_name, call_id, tools_by_name)
                    if denied_message is not None:
                        break
                if denied_message is not None:
                    print("工具结果：", denied_message.content)
                    messages.append(denied_message)
                    continue

                # 同一轮的工具按返回顺序执行，一个工具出错也会向模型回报结果。
                tool_started_at = time.perf_counter()
                # 主任务-③ 最长耗时30秒限制------3）
                if tool_started_at >= deadline:
                    reason = f"已达到 {max_execution_time:g} 秒运行时间上限。"
                    print(f"终止原因：{reason}")
                    return f"任务未完成：{reason}"

                try:
                    selected_tool = tools_by_name[tool_name]
                    tool_result = selected_tool.invoke(tool_args)
                except Exception as error:
                    tool_result = {"success": False, "error": str(error)}

                tool_elapsed = time.perf_counter() - tool_started_at
                print(f"工具 {tool_name} 耗时：{tool_elapsed:.3f} 秒")
                for hook in HOOKS["PostToolUse"]:
                    hook(tool_name, call_id, tool_result["success"])

                # 原始工具结果不变，根据预算限制决定是否压缩  L1工具层面压缩
                result_json = prepare_tool_result(tool_result, task_dir, MAX_TOOL_RESULT_CHARS, tool_name=tool_name)
                print("工具结果：", result_json)

                # 每个 ToolMessage 都使用原调用的 id，模型才能把结果和对应的请求配对。
                tool_message = ToolMessage(content=result_json, tool_call_id=call_id, name=tool_name)
                messages.append(tool_message)

        reason = f"已达到 {max_rounds} 轮上限，模型尚未给出最终回答。"
        print(f"终止原因：{reason}")
        return f"任务未完成：{reason}"
    finally:
        # 正常回答、达到轮数上限或异常退出时，都从这里打印汇总。
        task_elapsed = time.perf_counter() - task_started_at
        print(
            f"累计 Token：输入 {usage_totals.get('input', '未知')}，"
            f"输出 {usage_totals.get('output', '未知')}，"
            f"总计 {usage_totals.get('total', '未知')}"
        )
        missing_calls = usage_totals.get("missing_calls", 0)
        if missing_calls:
            print(f"有 {missing_calls} 次模型调用缺少 Token 数据，累计值只含已返回的用量。")
        print(f"任务总耗时：{task_elapsed:.3f} 秒")


class AnalyzerAgent:
    def run(
        self,
        root: str | Path | None = None,
        task: str = DEFAULT_TASK,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
        max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
        max_execution_time: float = DEFAULT_MAX_EXECUTION_TIME,
    ) -> str:
        """指定项目根目录时执行分析，无参调用供现有工作流继续使用。"""
        if root is None:
            return "项目分析智能体：模拟完成"
        return analyze_project(root, task, max_rounds, max_total_tokens, max_execution_time)


if __name__ == "__main__":
    from tools.lsp import close_servers

    # 调试自己的项目时，替换这个示例目录。
    # root = REPO_ROOT / "examples" / "lsp" / "java_project"
    root = Path(r"D:\utils\agent\test-shop-project")
    try:
        answer = analyze_project(root)
        print("\n__main__最终回答")
        print()
        print("\n", answer)
    finally:
        close_servers(root)
