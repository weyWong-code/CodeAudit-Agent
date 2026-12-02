from langgraph.graph import END, START, StateGraph

from agents.project_understanding import n1_project_understanding
from agents.vulnerability_discovery import n2_vuln_discovery
from agents.poc_generation import n3_poc_writing
from agents.vulnerability_verification import n4_vuln_verification
from agents.report_generation import n5_report_generation
from graph.state import AuditState


def build_workflow():
    workflow = StateGraph(AuditState)

    workflow.add_node("n1_project_understanding", n1_project_understanding)
    workflow.add_node("n2_vuln_discovery", n2_vuln_discovery)
    workflow.add_node("n3_poc_writing", n3_poc_writing)
    workflow.add_node("n4_vuln_verification", n4_vuln_verification)
    workflow.add_node("n5_report_generation", n5_report_generation)

    workflow.add_edge(START, "n1_project_understanding")
    workflow.add_edge("n1_project_understanding", "n2_vuln_discovery")
    workflow.add_edge("n2_vuln_discovery", "n3_poc_writing")
    workflow.add_edge("n3_poc_writing", "n4_vuln_verification")
    workflow.add_edge("n4_vuln_verification", "n5_report_generation")
    workflow.add_edge("n5_report_generation", END)

    return workflow.compile()
