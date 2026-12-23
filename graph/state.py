from typing import TypedDict


class AuditState(TypedDict):
    root: str  # 本次分析的项目根目录
    results: list[str]
