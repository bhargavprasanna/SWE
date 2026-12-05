# Requirements traceability (v4)

Follows *Software Requirements Engineering Report: Agentic AI-Based Churn Prediction* (v1.0, Oct 2026), sections 2 to 9. Every requirement has an ID and is traced user need, system requirement, design element, test.

## 1. Functional requirements (report section 3)
| ID | Sub-requirement | Constraint | Implemented in | Verified by |
|---|---|---|---|---|
| FR-01 | Accept client CSV exports and Stripe data | Schema variability | `main.py` upload (purpose train/test), `connectors.py` Stripe import | `test_pipeline`, `test_groq_agents` (Stripe) |
| FR-01 | Map inconsistent column names, tolerate missing fields | Schema variability | `features.py` (role detection, name-insensitive matching, median fill), `schema_check()` | `test_predict_on_a_different_file_shape`, `test_separate_test_file_is_checked_against_the_training_schema` |
| FR-01 | Clean, validate, transform to model-ready features; log quality issues | Schema variability | DataAgent, quality log shown on the dashboard | `test_pipeline` |
| FR-02 | Train on historical data; validate on held-out data and report metrics | Cold start | MLAgent (6 candidates), ModelReviewAgent, per-user model registry | `test_training_only_creates_a_model`, `test_each_client_trains_and_keeps_their_own_model` |
| FR-02 | **Retrain on a schedule or when drift is detected** | Drift | `workflows.maybe_retrain`, `scheduled_retrains`, hourly scheduler thread, settings *Automation* | `test_scheduled_and_drift_retraining_need_newer_labelled_data` |
| FR-02 | Rule-based fallback for new clients | Cold start | rule-based model, flagged unvalidated, never replaces a trained model | `test_cold_start_creates_rule_based_model...` |
| FR-03 | Risk score per customer, main factors, summary dashboards | Explainability | RiskAgent, InsightAgent, dashboard, CSV export | `test_prediction_uses_saved_model...`, `test_export_blocks_csv_injection` |
| FR-04 | Flag customers above a configurable threshold; notify the responsible team with an actionable message | Explainability | MonitorAgent; message goes to the client's own account email | `test_alert_email_goes_only_to_the_account_owner` |
| FR-04 | **Retention offers with a recorded justification** | Explainability | The app drafts one email per at-risk customer right after a prediction; each draft keeps its reason ("Why this offer"). **v5: drafts only, the app never sends them.** `_automation()` remains available through the API | `test_automation_drafts_offers_and_pushes_crm_but_never_sends` |
| FR-05 | **Push scores and alerts into the client's CRM** | Third-party limits | `crm.py` signed webhook adapter, available through the API (no screen in v5, the interface was simplified) | `test_crm_push_sends_signed_minimal_payload_with_retries` |
| FR-05 | Integrate incrementally, one system at a time | Third-party limits | adapter class per CRM, one connection per client; the first adapter is a generic webhook | `test_crm_url_is_validated` |
| FR-05 | Retry failed calls, tolerate downtime | Third-party limits | bounded retries with back-off and Retry-After, idempotency keys, outcome log per push | same test (retry, outage, 4xx) |

## 2. User requirements to system requirements (section 2)
| User need | System requirement | NFR area |
|---|---|---|
| Clear churn risk insights | Validated models, risk bands, per-customer drivers | Performance, reliability |
| Easy to use and understand | Left-to-right workflow, train first then test file, schema check with plain messages | Usability, scalability |
| Timely and actionable alerts | MonitorAgent alerts, optional auto offers, CRM alert event | Performance |
| Trusted and transparent predictions | Held-out metrics, model review, recorded justification, per-user private data, audit log | Security and privacy |
| Seamless integration with workflows | REST API, CSV export, email, CRM webhook, Android app | Reliability and availability |

## 3. Non-functional requirements (section 4)
| Area | Report measure | How it is met | Status |
|---|---|---|---|
| Performance | latency per prediction, batch throughput | every prediction records seconds, customers per second and ms per customer (shown on the dashboard) | Measured; no target is claimed. Agree targets with stakeholders |
| Reliability and availability | uptime target, retries | bounded retries (agents, SMTP, Stripe, CRM), results in SQLite, health check, restart policy | Single instance; no uptime figure claimed |
| Security and privacy | encryption in transit and at rest, role-based access, privacy regulations | HTTPS when deployed; scrypt passwords, signed expiring tokens, login throttling; **roles (admin, client)** with admin limited to account management; per-user isolation; contact data kept out of prompts and CRM payloads; account deletion | At-rest encryption relies on an encrypted disk/volume (not application-level). Compliance (GDPR etc.) remains the operator's responsibility |
| Usability and accessibility | WCAG, user testing | keyboard operable, labelled controls, focus styles, skip link, not colour-only, reduced motion | Designed to WCAG 2.1 AA practices; no formal audit or user test done |
| Scalability and maintainability | growth, modular agents, monitoring | modular agents and graphs, configuration per client, logs; scale-out needs PostgreSQL and a job queue | Single-node SQLite |

## 4. Software constraints (section 5)
| Constraint | Design response | Verified by |
|---|---|---|
| Data quality and schema variability | flexible mapping and validation in DataAgent; schema check for test files | `test_pipeline`, schema-check tests |
| Cold start | rule-based fallback until labelled data exists | `test_cold_start...` |
| Third-party API limits | retries, back-off, Retry-After for Stripe, SMTP and CRM; idempotency keys. No webhook receiver or queue yet | `test_stripe_connector_paginates_and_retries`, CRM tests |
| Model explainability | top drivers per flag, rationale per offer, email guardrails | `test_llm_copy_that_breaks_guardrails...` |

## 5. Risks and mitigation (section 9)
| Risk | Mitigation in the product |
|---|---|
| Poor or inconsistent client data | schema mapping, validation, quality log, schema check |
| Model accuracy degrades from drift | MonitorAgent drift status, scheduled or drift-triggered retraining on newer labelled data |
| No labels for new clients | rule-based fallback, labelled as unvalidated |
| Stripe limits or webhook failures | retries with back-off. Not done: incoming Stripe webhooks and a durable queue |
| Unexplained automated offers erode trust | recorded justification, human approval before any send |

## 6. Process, development model and change control (sections 6 to 8)
- **Model:** iterative refinement. Each release below is one iteration (see `CHANGES.md`: v2 agents and email, v3 accounts and per-user models, v4 report coverage).
- **Process steps:** elicit (reports, slides, user prompts) → analyse and prioritise (this matrix) → validate (tests, schema checks) → document (this SRS-aligned file) → manage and evolve (below).
- **Change control:** raise the change, assess scope, schedule and risk, update this file and `CHANGES.md`, bump the version. Each iteration ends by reviewing requirements against user feedback and model performance (the drift and metrics screens).

## 7. Known gaps against the report
Incoming Stripe webhooks and a durable job queue; application-level encryption at rest; a formal WCAG audit; agreed numeric performance and uptime targets; CRM adapters beyond the generic signed webhook. They are listed so they can be prioritised in the next iteration.


## Added in v6
| Need | Where it is met |
|---|---|
| Test file does not match the trained schema: warn the user with specifics | `features.schema_check` (missing, wrong type, found, extra columns) and the popup in `static/app.js` (`schemaDialog`) |
| Continue prediction after a mismatch using general AI | `POST /api/predict/general`, `general_ai.py`, `workflows._prepare_general`; tests in `tests/test_v6.py` |
| No customer data to the AI | `general_ai.private_columns` hides id, contact and consent columns; Groq receives names, types and aggregates only (tested) |
| Normal sign-up only | Google and passwordless sign-in removed (`tests/test_accounts.py::test_there_is_no_google_or_passwordless_sign_in`) |
| Accounts must persist | `settings.storage_status`, red warning banners, `/api/health`, Docker entrypoint, `render.yaml` (tests in `tests/test_v6.py`) |
