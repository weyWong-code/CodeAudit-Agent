"""为同步 Agent 任务创建 Langfuse Trace，统一追踪内部的 LangChain 调用。"""

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from typing import Any

from langchain_core.runnables.config import ensure_config, merge_configs, set_config_context
from langfuse import Langfuse, get_client
from langfuse.langchain import CallbackHandler

logger = logging.getLogger(__name__)
# 只在已开启追踪的任务上下文中使用客户端，独立调用工具时不产生零散的 Trace。
_task_client: ContextVar[Langfuse | None] = ContextVar("task_client", default=None)


@contextmanager
def trace_round(round_number: int) -> Iterator[None]:
    """为当前轮次创建 Span，轮内模型、工具和事件自动挂在它下面。"""
    client = _task_client.get()
    with ExitStack() as stack:
        if client is not None:
            try:
                stack.enter_context(client.start_as_current_observation(
                    name=f"Round {round_number}", as_type="span", metadata={"round_number": round_number},
                ))
            except Exception as error:
                logger.warning("Langfuse 创建轮次节点失败：%s", error)
        # 只执行一次循环体，提前返回、跳出循环或抛出异常时也会关闭本轮节点。
        yield


def trace_event(name: str, before: dict[str, Any], after: dict[str, Any]) -> None:
    """在 Preview 中分开展示裁剪前后的统计，同时保留原有 Metadata。"""
    client = _task_client.get()
    if client is None:
        return
    try:
        client.create_event(
            name=name,
            input=before,
            output=after,
            metadata={**before, **after},
        )
    except Exception as error:
        logger.warning("Langfuse 记录事件 %s 失败：%s", name, error)


def _flush(client: Langfuse) -> None:
    """根节点结束后提交剩余记录，提交失败时保留 Agent 的执行结果。"""
    try:
        client.flush()
    except Exception as error:
        logger.warning("Langfuse 提交失败：%s", error)


def trace_agent(name: str) -> Callable:
    """用指定名称追踪一次完整任务，其他同步 Agent 也可以使用此装饰器。"""
    def decorate(func: Callable) -> Callable:
        """保留原函数的参数和返回值。"""
        @wraps(func)
        def run(*args: Any, **kwargs: Any) -> Any:
            """为本次任务绑定一个回调，所有返回路径都会关闭追踪。"""
            if os.getenv("LANGFUSE_TRACING_ENABLED", "false").lower() != "true":
                return func(*args, **kwargs)

            # 使用项目明确配置的服务地址，避免缺少本地地址时 SDK 默认连接云端。
            required = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
            if not all(os.getenv(key) for key in required):
                logger.warning("Langfuse 配置不完整，本次跳过追踪。")
                return func(*args, **kwargs)

            # 退出时按相反顺序释放上下文、结束根节点，最后 flush。
            with ExitStack() as stack:
                try:
                    client = get_client()
                    stack.callback(_flush, client)
                    arguments = signature(func).bind(*args, **kwargs)
                    arguments.apply_defaults()
                    root = stack.enter_context(client.start_as_current_observation(
                        name=name, as_type="agent", input=arguments.arguments.get("task"),
                    ))
                    # LangChain 的模型和工具都会继承当前任务的回调，任务结束后自动恢复。
                    config = merge_configs(ensure_config(), {"callbacks": [CallbackHandler()]})
                    context = stack.enter_context(set_config_context(config))
                    context.run(_task_client.set, client)
                    print(f"[Langfuse] {name} Trace ID：{root.trace_id}")
                except Exception as error:
                    logger.warning("Langfuse 初始化失败，本次跳过追踪：%s", error)
                    return func(*args, **kwargs)

                # 业务调用放在初始化异常处理之外，避免 Agent 抛错时被重复执行。
                result = context.run(func, *args, **kwargs)
                try:
                    root.update(output=result)
                except Exception as error:
                    logger.warning("Langfuse 记录任务输出失败：%s", error)
                return result

        return run

    return decorate
