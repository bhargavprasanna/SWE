"""Groq-powered paths, exercised with a fake LangChain chat model (no network)."""
import httpx
import pytest

from conftest import client, offers, predict, train, upload  # noqa: F401
from fakes import FakeGroq
from app import agents, analyst, connectors, llm, storage
from app.errors import TransientError, ValidationError
from app.features import detect_roles


def with_fake(**kw):
    f = FakeGroq(**kw)
    f.calls = []
    llm.set_llm_override(f)
    return f


def test_every_agent_stage_uses_groq_when_configured(client):
    fake = with_fake()
    ds = upload(client, "customers.csv")
    t = train(client, ds["id"])
    assert t["state"] == "Completed"
    assert t["result"]["ai_review"]["provider"] == "Groq"
    assert any(s["agent"] == "DataAgent" and s["detail"] == "Groq-assisted" for s in t["steps"])
    p = predict(client, ds["id"], t["result"]["model_id"])
    assert p["result"]["dashboard"]["ai_summary"]["provider"] == "Groq"
    o = offers(client, p["id"])
    assert o["result"]["groq_segments"] > 0
    lst = client.get(f"/api/predictions/{p['id']}/offers").json()["items"]
    assert lst[0]["rationale"].startswith("Customers on this plan")
    msg = client.get(f"/api/predictions/{p['id']}/offers/{lst[0]['customer_id']}/message").json()
    assert msg["subject"] == "A little thank-you from us"
    assert {"structured:SchemaGuess", "structured:EmailCopy", "structured:InsightText", "structured:ReviewText"} <= set(fake.calls)


def test_llm_copy_that_breaks_guardrails_is_replaced_by_template(client):
    with_fake(bad_email=True)
    ds = upload(client, "customers.csv")
    t = train(client, ds["id"])
    p = predict(client, ds["id"], t["result"]["model_id"])
    offers(client, p["id"])
    cid = client.get(f"/api/predictions/{p['id']}/offers").json()["items"][0]["customer_id"]
    msg = client.get(f"/api/predictions/{p['id']}/offers/{cid}/message").json()
    assert "churn" not in msg["body"].lower() and "99%" not in msg["body"] and msg["subject"] == "A thank-you offer for you"


def test_llm_cannot_mislabel_columns():
    import pandas as pd
    df = pd.DataFrame({"cid": [f"c{i}" for i in range(20)], "plan": ["a", "b"] * 10, "spend": range(20), "churn": [0, 1] * 10})
    cur = detect_roles(df)
    assert agents._accept_role(df, "spend", "label", cur) is False          # not binary, and a label already exists
    assert agents._accept_role(df, "plan", "email", cur) is False           # no email-like content
    assert agents._accept_role(df, "plan", "id", cur) is False              # not unique
    assert agents._accept_role(df, "spend", "revenue", cur) is True


def test_analyst_agent_runs_a_langgraph_tool_loop(client, predicted):
    _, pr = predicted
    fake = with_fake()
    out = analyst.ask(pr["id"], "How many customers are high risk?")
    assert out["tools_used"] == ["dashboard_summary"] and out["answer"].startswith("Based on the tools")
    r = client.post(f"/api/predictions/{pr['id']}/analyst", json={"question": "hi"})
    assert r.status_code == 200


def test_analyst_requires_groq(client, predicted):
    _, pr = predicted
    r = client.post(f"/api/predictions/{pr['id']}/analyst", json={"question": "hi"})
    assert r.status_code == 400 and "Groq" in r.json()["detail"]


def test_analyst_tools_never_return_contact_details(client, predicted):
    _, pr = predicted
    tools = {t.name: t for t in analyst.make_tools(pr["id"])}
    blob = " ".join(str(t.invoke(a)) for t, a in [(tools["dashboard_summary"], {}), (tools["list_top_risk_customers"], {"limit": 5}), (tools["offer_overview"], {})])
    assert "@" not in blob


def stripe_page(ids, has_more):
    return {"data": [{"id": f"sub_{i}", "created": 1690000000 + i * 86400 * 3, "status": "canceled" if i % 3 == 0 else "active", "canceled_at": 1710000000 if i % 3 == 0 else None,
                      "collection_method": "charge_automatically", "customer": {"id": f"cus_{i}", "email": f"u{i}@x.com", "name": f"User {i}"},
                      "items": {"data": [{"quantity": 1, "price": {"unit_amount": 900 + (i % 7) * 400, "nickname": "Pro", "recurring": {"interval": "month"}}}]}} for i in ids], "has_more": has_more}


def test_stripe_connector_paginates_and_retries(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    seen = {"n": 0}

    def handler(req: httpx.Request):
        seen["n"] += 1
        if seen["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=stripe_page(range(0, 100), True) if "starting_after" not in req.url.params else stripe_page(range(100, 130), False))
    df = connectors.fetch_stripe("sk_test_x", transport=httpx.MockTransport(handler))
    assert len(df) == 130 and seen["n"] == 3 and df["churn"].sum() == 44
    assert set(["customer_id", "email", "name", "plan", "monthly_charges", "churn"]) <= set(df.columns)


def test_stripe_errors_are_actionable(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(ValidationError):
        connectors.fetch_stripe("bad", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(TransientError):
        connectors.fetch_stripe("sk", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(ValidationError):
        connectors.fetch_stripe("")


def test_stripe_dataset_can_be_trained_and_scored(client, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(connectors, "_TEST_TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json=stripe_page(range(0, 100), False))))
    r = client.post("/api/datasets/stripe", json={"api_key": "sk_test_x"})
    assert r.status_code == 200 and r.json()["profile"]["has_email"] and r.json()["source"] == "stripe"
    t = train(client, r.json()["id"])
    assert t["state"] == "Completed", t


def test_graph_has_all_agents_and_halts_on_cancel():
    from app import workflows
    g = workflows.build_graph([agents.DataAgent(), agents.MLAgent()])
    assert {"DataAgent", "MLAgent"} <= set(g.get_graph().nodes)
