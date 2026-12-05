# Churn Platform

Find the customers who may leave, see why, and get a ready-to-send **email draft for each one**. The app never emails your customers: you read, change and copy each draft, or open it in your own email app.

If a file's columns do not match your trained model, a popup shows exactly what differs and you can **continue with the general AI**.

Behind the screens, a team of **LangGraph agents** (with **Groq** as the optional language model) does the work. Users never see any of that.

```
 Teach the app ──► Check customers ──► Email drafts
 (past customers,   (current customers,   (one per customer at risk,
  who left)          who may leave, why)   searchable, editable, copy / CSV)
```


| Step | LangGraph agents | Where Groq is used |
|---|---|---|
| Train | DataAgent → MLAgent → ModelReviewAgent | Reads column metadata to assign roles; writes the model review |
| Predict | DataAgent → RiskAgent → MonitorAgent → InsightAgent | Writes the analyst summary from aggregate numbers |
| Offers | OfferAgent → MessageAgent | Explains each offer segment; drafts the customer email |
| Predict, different columns | GeneralAI (column mapping) → the Predict agents | Matches column names to the trained model's; falls back to scoring the file on its own columns |
| Ask the analyst | assistant ⇄ tools loop | Answers questions by calling tools over saved results |

**Privacy by design:** Groq only ever sees column names/types and aggregate numbers. Customer emails, names and phone numbers stay in your database and are never put in a prompt.
**Never blocks:** without a Groq key every agent falls back to deterministic logic, so the app still works.

## Quick start

```bash
./scripts/setup.sh                 # Windows: .\scripts\setup.ps1
# edit backend/.env  ->  GROQ_API_KEY=...  (SMTP_PASSWORD and SMTP_USER for email)
./scripts/start.sh                 # Windows: .\scripts\start.ps1
```
Open http://localhost:8000, **create an account**, then on **Teach the app** upload `sample_data/customers.csv` (the model is saved to your account). On **Predict** choose a separate test file such as `sample_data/customers_no_labels.csv`, then continue through Offers and Send. Every user has private data and models.

**Deploying? Read the persistent-disk note first:** without a disk, hosts erase accounts on every restart (docs/SETUP_AND_DEPLOY.md).
Full instructions, email setup, Docker, cloud deployment and the Android app: **[docs/SETUP_AND_DEPLOY.md](docs/SETUP_AND_DEPLOY.md)**.
How each requirement in the Software Requirements Engineering report is met: **[docs/TRACEABILITY.md](docs/TRACEABILITY.md)**.
What changed from the original zip: **[docs/CHANGES.md](docs/CHANGES.md)**.

## Layout

```
backend/app/
  main.py        REST API (FastAPI)            workflows.py  the four LangGraph graphs
  agents.py      all specialist agents         analyst.py    tool-calling analyst agent
  features.py    schema detection + saved feature spec
  general_ai.py  column mapping + fresh scoring    explain.py    plain-language audit log
  llm.py         Groq via LangChain            mailer.py     SMTP / dry-run email
  connectors.py  Stripe import                 storage.py    SQLite persistence
  static/        web app (installable PWA)
android/         WebView app shell             tests/        pytest suite (72 tests)
```

## Tests

```bash
cd tests && python -m pytest -q        # or from the repo root:  python -m pytest tests -q
```
Groq, SMTP and Stripe are replaced by fakes in the tests (no network, no keys needed).
