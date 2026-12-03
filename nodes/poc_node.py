from agents.poc_agent import PoCAgent
from graph.state import AuditState


def n3_poc_writing(state: AuditState) -> AuditState:
    result = PoCAgent().run()
    return {"results": [*state["results"], result]}
