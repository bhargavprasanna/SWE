"""Analyst agent: a LangGraph tool-calling loop (Groq model + tools over saved results).

Tools return aggregates and per-customer *explanations*, never contact details.
"""
from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from . import llm, storage
from .errors import ValidationError

SYSTEM = ("You are the churn analyst agent. Answer ONLY from tool results; call tools to get facts. "
          "Quote numbers exactly as returned. If the tools do not contain the answer, say you do not know. "
          "Never speculate about causes, never promise churn reduction, and keep answers under 120 words.")


def make_tools(run_id: str):
    def dump(x):
        return json.dumps(x, default=str)[:6000]

    @tool
    def dashboard_summary() -> str:
        """KPIs for this prediction: customers scored, risk counts, average score, top drivers, drift status."""
        d = storage.get_run(run_id)["result"]["dashboard"]
        return dump({k: d[k] for k in ("customers_scored", "high", "medium", "low", "avg_score", "revenue_at_risk", "top_factors", "domain", "drift")})

    @tool
    def list_top_risk_customers(limit: int = 10, level: str = "High") -> str:
        """Highest-scoring customers (ids, score, plan, drivers). level is High, Medium or Low."""
        rows = storage.q("SELECT customer_id, plan, score, level, factors FROM assessments WHERE run_id=? AND level=? ORDER BY score DESC LIMIT ?",
                         (run_id, level.capitalize(), max(1, min(int(limit), 25))))
        return dump([{**r, "factors": storage.L(r["factors"], [])} for r in rows])

    @tool
    def explain_customer(customer_id: str) -> str:
        """Score, risk level, top drivers and proposed offer for one customer id."""
        r = storage.q1("SELECT * FROM assessments WHERE run_id=? AND customer_id=?", (run_id, customer_id))
        if not r:
            return "No such customer in this prediction."
        o = storage.q1("SELECT offer_type, rationale, status FROM offers WHERE run_id=? AND customer_id=?", (run_id, customer_id))
        return dump({"customer_id": customer_id, "plan": r["plan"], "score": r["score"], "level": r["level"],
                     "drivers": storage.L(r["factors"], []), "offer": o})

    @tool
    def plan_breakdown() -> str:
        """Average churn score and high-risk share per plan."""
        return dump(storage.get_run(run_id)["result"]["dashboard"]["by_plan"])

    @tool
    def offer_overview() -> str:
        """How many offers exist per status and their estimated cost."""
        rows = storage.q("SELECT status, COUNT(*) n, ROUND(SUM(COALESCE(cost,0)),2) cost FROM offers WHERE run_id=? GROUP BY status", (run_id,))
        return dump(rows or "No offers have been generated yet.")

    @tool
    def model_info() -> str:
        """Which model scored this run, its mode and held-out metrics."""
        return dump(storage.get_run(run_id)["result"]["dashboard"]["model"])

    return [dashboard_summary, list_top_risk_customers, explain_customer, plan_breakdown, offer_overview, model_info]


def ask(run_id: str, question: str) -> dict:
    run = storage.get_run(run_id)
    if not run or run["kind"] != "predict" or run["state"] != "Completed":
        raise ValidationError("Choose a completed prediction run first.")
    model = llm.get_llm()
    if model is None:
        raise ValidationError("The analyst needs Groq. Add GROQ_API_KEY to backend/.env and restart.")
    tools = make_tools(run_id)
    bound = model.bind_tools(tools)

    def assistant(state: MessagesState):
        return {"messages": [bound.invoke([SystemMessage(content=SYSTEM)] + state["messages"])]}

    g = StateGraph(MessagesState)
    g.add_node("assistant", assistant)
    g.add_node("tools", ToolNode(tools))
    g.add_edge(START, "assistant")
    g.add_conditional_edges("assistant", tools_condition)
    g.add_edge("tools", "assistant")
    out = g.compile().invoke({"messages": [HumanMessage(content=question[:500])]}, config={"recursion_limit": 10})
    used = [c["name"] for m in out["messages"] if isinstance(m, AIMessage) for c in (m.tool_calls or [])]
    final = next((m for m in reversed(out["messages"]) if isinstance(m, AIMessage) and m.content), None)
    return {"answer": llm._text(final.content) if final else "I could not produce an answer.", "tools_used": used}
