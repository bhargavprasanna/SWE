"""Plain-language explanations for every audit event, so clients know what the system did and why."""
from __future__ import annotations


class _D(dict):
    def __missing__(self, k):
        return "?"


E = {
    "training_started": ("Training started", "The AI agents began learning from your past customers (file {dataset})."),
    "prediction_started": ("Prediction started", "The AI agents began scoring your current customers with the saved model."),
    "general_ai_used": ("General AI used", "The file did not match the trained model, so the general AI ({strategy}) was used. {coverage} of the model's columns could be matched{groq}."),
    "DataAgent_ok": ("Data Agent finished", "Matched your columns to roles (ID, plan, revenue, contact), filled gaps and built model-ready features. Contact details are kept separate and are never used for scoring or sent to the AI."),
    "MLAgent_ok": ("ML Agent finished", "Training: compared eight algorithms and ensembles on customers they had not seen and kept the most accurate. Prediction: no model was trained."),
    "ModelReviewAgent_ok": ("Model review finished", "A plain-language review of the model was written from its test results (numbers only)."),
    "RiskAgent_ok": ("Risk Agent finished", "Converted each churn probability into High / Medium / Low using your thresholds and listed the top factors behind each score."),
    "MonitorAgent_ok": ("Monitor Agent finished", "Flagged customers above your alert level, checked whether your customers now look different from the training data (drift) and emailed you a summary if email is set up."),
    "InsightAgent_ok": ("Insight Agent finished", "Prepared the dashboard: risk mix, churn by plan, main drivers and business insights."),
    "OfferAgent_ok": ("Offer Agent finished", "Matched each at-risk customer to a retention offer based on plan tier, risk level and main churn driver."),
    "MessageAgent_ok": ("Message Agent finished", "Wrote a personal email draft for every offer. Drafts are never sent to customers by the app."),
    "model_activated": ("Model activated", "Model {model} is now the active model for new predictions."),
    "model_saved": ("New model saved", "Model {model} ({mode}) was saved to your account."),
    "scored": ("Customers scored", "{n} customers were scored with model {model}: {high} high risk. Drift status: {drift}. Nothing is sent to customers automatically."),
    "offer_generation_started": ("Email drafts started", "Writing a retention offer and email draft for each customer at risk."),
    "offers_ready": ("Email drafts ready", "Offers and drafts are ready for you to read, edit and approve."),
    "offers_approved": ("Offers approved", "{approver} marked {count} offer(s) as approved."),
    "offers_rejected": ("Offers rejected", "{count} offer(s) were rejected."),
    "auto_offers_triggered": ("Drafts created automatically", "{customers} customers were at or above the alert level, so drafts were written automatically. {justification}"),
    "auto_retrain_triggered": ("Automatic retraining", "The app retrained on your newest training file ({reason})."),
    "crm_push": ("Sent to your CRM", "Scores and alerts were sent to your connected CRM."),
    "automation_error": ("Automation problem", "An automatic step failed ({reason}). Your results are not affected."),
    "failed": ("Job failed", "{reason} No results were produced. Correct the file and upload it again."),
    "cancelled": ("Job cancelled", "The job was cancelled by a user."),
    "email_test": ("Test email", "A test email was sent to {to}."),
}


def explain(run: dict, ev: dict) -> dict:
    name = ev.get("event", "")
    detail = {k: v for k, v in ev.items() if k not in ("ts", "event")}
    if "coverage" in detail:
        detail["coverage"] = f"{round(float(detail['coverage']) * 100)}%"
        detail["groq"] = " (Groq helped)" if detail.get("groq") else ""
    if "_retry" in name:
        t, x = "Agent retried", f"{name.split('_retry')[0]} hit a temporary problem and was retried automatically (attempt {detail.get('attempt', '?')}). Retries are limited."
    else:
        t, x = E.get(name, (name.replace("_", " ").capitalize(), "System event."))
        x = x.format_map(_D(detail))
    kind = {"train": "Training", "predict": "Prediction", "offers": "Email drafts"}.get(run["kind"], run["kind"].title())
    return {"ts": ev.get("ts"), "event": name, "title": t, "explanation": x, "run_id": run["id"], "kind": kind}
