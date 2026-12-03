from agents.analyzer_agent import AnalyzerAgent
from graph.state import AuditState


def n1_project_understanding(state: AuditState) -> AuditState:
    result = AnalyzerAgent().run()
    return {"results": [*state["results"], result]}
