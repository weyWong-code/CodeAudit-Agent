from agents.scanner_agent import ScannerAgent
from graph.state import AuditState


def n2_vuln_discovery(state: AuditState) -> AuditState:
    result = ScannerAgent().run()
    return {"results": [*state["results"], result]}
