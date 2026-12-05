# Version 6: reference look, schema popup with general AI, no Google, accounts that stay

- **Look:** the interface now follows the reference project (dark navy theme, hero sign-in page, sidebar with Dashboard, Train model, Predict, Review & approve, Offers & reasons, Ask the AI, Models, Audit log, Settings, KPI cards, donut and bar charts).
- **Schema popup:** when a prediction file does not match the trained model, a dialog lists the columns the model expects (matched, missing, wrong type), the columns found, and the columns not used. From there you can choose another file, continue anyway (typical values), or **continue with the general AI**.
- **General AI (`POST /api/predict/general`):** Groq matches your columns to the model's (it sees only column names, types and averages, never customer values, ids or contact columns; every suggestion is validated against the data; built-in synonym matching works without Groq). With at least 70% of the columns matched, the trained model scores the file. Otherwise the file is scored on its own columns with transparent rules and labelled "estimate, not validated". It never trains on the test file.
- **Merged features:** one Review & approve page (table, approvals, exports, CRM push) linked to one Offers & reasons page (reasons, offer, editable email draft, copy, open in your email app, email it to yourself). Stripe import sits on the Train page; thresholds, automation (drafts, retraining, CRM push), CRM connection, email/AI status and admin sit on Settings.
- **From the reference:** sample files you can load with one click, a Models page (activate any version), a plain-language Audit log, 8 algorithms with balanced accuracy and cross-validated AUC, driver weights, and a run picker.
- **No Google, no code sign-in:** Google sign-in and "email me a sign-in code" are gone from the API, screens, Android app and docs. Accounts use a normal email and password. Forgot-password and email confirmation by code remain when email is configured.
- **Three secrets:** only `SECRET_KEY`, `GROQ_API_KEY` and `SMTP_PASSWORD` are needed (plus the sending address `SMTP_USER`). SMTP host defaults to Gmail. The first account is the administrator.
- **Fix: accounts disappearing after reopening the site.** Cause: temporary storage on the host (and, in the reference project, a committed database file). The app now detects it, warns clearly, explains failed sign-ins, and the Docker image and `render.yaml` are set up for a persistent disk. See docs/SETUP_AND_DEPLOY.md.
- **Also fixed:** the Docker image did not include the sample files; a mounted disk owned by root could not be written by the non-root user; the full test suite no longer fails when run together.
- The app still never emails customers.

# Version 5: simple screens, email codes, drafts only

- **Drafts only:** the app no longer sends email to customers. Every at-risk customer gets a personal draft (greeting by first name, signed by the sender) that can be edited, copied, opened in the user's email app or downloaded as CSV. The send, delivery-log and test-email routes were removed. SMTP is now used only for account emails.
- **Search:** the drafts list is searchable by name, email, customer id, plan, offer and subject, and filterable by risk and status. The customer list is searchable by name and email too.
- **Accounts without a Google client ID:** email confirmation at sign-up, "Email me a sign-in code" (a new address becomes an account), and **Forgot password** with a code. Codes are 6 digits, expire after 10 minutes, lock after 5 wrong tries and are rate-limited. They need working SMTP on the server; otherwise accounts work without confirmation and these options are hidden. The Google button still appears automatically if `GOOGLE_CLIENT_ID` is set.
- **User-friendly screens:** a new, shorter interface (Teach the app, Check customers, Email drafts, Ask a question when AI is available, Settings). No technical wording, no key or provider status messages, no Stripe, CRM or automation screens. Quality is explained in plain words. Those backend features remain in the API but are not shown.
- **Android:** email links open the phone's email app.

# Version 4: coverage of the Software Requirements Engineering report

- **FR-02 retraining:** per-client *Automation* settings. The platform retrains on a schedule (hourly check) or when drift is detected, but only when a training file newer than the active model exists; otherwise it says what to upload.
- **FR-04 auto-triggered offers:** optional. After a prediction, offers for at-risk customers are drafted with a recorded justification (audit event and per-offer rationale). Sending still needs human approval and consent.
- **FR-05 CRM integration:** Settings, *CRM connection* (signed JSON webhook). Push scores and alerts manually or automatically, with retries, back-off, idempotency keys and a push log. Only ids, scores, risk, factors and offer status are sent. URLs must be https and cannot point at private or local addresses.
- **Role-based access:** `ADMIN_EMAILS` become administrators who can list, disable and enable accounts (usage counts only, never customer data). Disabled accounts cannot sign in.
- **Performance measures:** each prediction records seconds, customers per second and ms per customer.
- **Privacy fix:** team alert emails now go to the signed-in client's own address. The global `ALERT_EMAIL_TO` setting was removed because in a multi-client server it would send one client's customers to another inbox.
- **Docs:** `TRACEABILITY.md` rewritten to the report's structure, including risks, change control and known gaps.

# Version 3: client accounts, Google sign-in, per-user models

- **Accounts:** email + password sign-up and login (scrypt-hashed passwords, signed expiring tokens, login throttling) and **Google sign-in** (ID token verified against Google and your `GOOGLE_CLIENT_ID`). The old shared `API_KEY` is replaced by per-user login.
- **Per-user isolation:** datasets, models, runs, predictions, offers, deliveries, settings and the audit log belong to one user. Other users get 404 for ids they do not own. Existing v2 rows have no owner and stay invisible; re-upload and retrain after upgrading.
- **Train first, then test:** new users are sent to Train. The model is saved to their account. Prediction uses a separate **test file**, checked against the model's schema (`match` / `partial` / `mismatch`) before scoring. Partial files need an explicit "Run anyway".
- **Android:** native Google sign-in passes the ID token to the web app; optional fixed signing key so the SHA-1 registered with Google stays valid.
- **Safety:** test emails only go to the signed-in user's own address; `ALLOW_SIGNUP=false` makes the server invite-only; users can delete their account and all data.

# What changed from the original zip

## Security and hygiene
- **A real-looking Groq key was inside `backend/.env` in the zip.** Treat it as exposed: revoke it at console.groq.com/keys and create a new one. The new project ships only `.env.example` and a `.gitignore` that excludes `.env`.
- Removed `.venv`, `.gradle`, `.pytest_cache`, Android build output and duplicate CSV files.
- Optional `API_KEY` protects every endpoint; uploads are size-limited; CSV exports are protected against spreadsheet-formula injection; email headers are checked against injection; contact details are masked in the API and never sent to Groq.

## Structure
- **One monolithic job split into separate steps.** Training, prediction, offers and sending are separate endpoints, LangGraph graphs and UI pages.
- **Models are saved and reusable.** The learned feature spec (column roles, medians, category levels, date references) is stored with the model, so any later CSV, with different column order, missing columns or new categories, is scored consistently.
- **Jobs, models and results are stored in SQLite** instead of memory, so a restart no longer loses everything.

## Bugs fixed
| Problem in the original | Fix |
|---|---|
| Scores were standardised against the *batch being scored*, so predicting a new file would give inconsistent explanations | Training mean/std and rule-based percentiles are saved with the model |
| One Groq call per customer for offer rationales (slow, rate-limited) | One call per *segment* (at most 12), the rest use templates |
| Cancelling a job did not stop later agents, and the final state was overwritten with "Failed" | Conditional LangGraph edges halt on cancel; a cancel before start is respected |
| Settings accepted any value; `max_retries` was never used | Validated (thresholds ordered, ranges checked) and actually applied |
| Drift was only described, never computed | Mean-score shift, score distribution index and feature shifts are computed on every prediction |
| LLM column-role suggestions were trusted blindly | Every suggestion is checked against the data (a "label" must be binary, an "email" must look like email, and so on) |
| A missing Groq key could be cached as "no model" until restart | The key is read on each call |
| Possible label leakage went unnoticed | Features almost perfectly correlated with the label are dropped and logged |
| The `id` column rule matched names such as `paid` | Token-based detection |
| Consent defaulted silently | Explicit: honour a consent column if present, otherwise the user must confirm |
| Android app allowed plain HTTP always, could not save exports, and showed a blank page offline | HTTP only for http:// builds, exports saved to Downloads, friendly offline page |

## New features
- Email offers to customers whose address is in the CSV (SMTP, with a dry-run mode, approval, consent checks, retries, no duplicate sends, opt-out footer).
- Stripe import with retry and back-off for rate limits and outages.
- Rule-based cold-start model that never replaces a validated model automatically.
- Alerts for at-risk customers, optional email summary to your team, drift detection.
- Analyst agent (LangGraph tool loop) answering questions about a finished prediction.
- Installable web app (PWA), Docker, docker-compose, Render blueprint, APK build workflow.
