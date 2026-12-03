from agents.reporter_agent import ReporterAgent
from graph.state import AuditState


def n5_report_generation(state: AuditState) -> AuditState:
    result = ReporterAgent().run()
    return {"results": [*state["results"], result]}
