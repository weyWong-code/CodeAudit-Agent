from agents.analyzer_agent import AnalyzerAgent
from graph.state import AuditState


def n1_project_understanding(state: AuditState) -> dict[str, list[str]]:
    root = state["root"]
    result = AnalyzerAgent().run(root)
    # 只更新 results，LangGraph 会保留原来的 root。
    return {"results": [*state["results"], result]}
