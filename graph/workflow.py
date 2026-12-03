from langgraph.graph import END, START, StateGraph

from graph.state import AuditState
from nodes.analyzer_node import n1_project_understanding
from nodes.scanner_node import n2_vuln_discovery
from nodes.poc_node import n3_poc_writing
from nodes.validator_node import n4_vuln_verification
from nodes.reporter_node import n5_report_generation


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
