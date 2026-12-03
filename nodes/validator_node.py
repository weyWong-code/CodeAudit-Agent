from agents.validator_agent import ValidatorAgent
from graph.state import AuditState


def n4_vuln_verification(state: AuditState) -> AuditState:
    result = ValidatorAgent().run()
    return {"results": [*state["results"], result]}
