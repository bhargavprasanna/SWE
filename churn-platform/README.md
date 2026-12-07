# Churn Prediction System
Per-company accounts, separate **Train** (labelled history) and **Predict** (unlabelled customers) flows, 8 competing models + calibration,
plan-aware offers, multi-customer review with a sidebar of actions, and a plain-language audit log. See Setup_and_Run_Guide.pdf.
```
pip install -r backend/requirements.txt && python sample_data/make_sample.py
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 8000        # open http://localhost:8000 and Register your company
python -m pytest tests -q                                            # from project root (about 2 minutes)
```
Data, models and logs live in DATA_DIR (default: ./data). APK: push to GitHub, run the "Build APK" workflow with your backend URL.

## Keeping data permanently (fixes "Invalid credentials after reopening")
Render's free web service has a **temporary disk**. Whenever the app restarts, redeploys or wakes up after being idle, that disk is erased, and with it the
accounts, trained models and results. The app now copies all of that into a free **Postgres** database and restores it on start-up.
(It is deliberately *not* saved to the GitHub repository: it contains password hashes and company data.)

1. Create a free database at https://neon.tech (or Supabase). Copy its connection string, which looks like `postgresql://user:password@host/dbname?sslmode=require`.
   Avoid Render's own free Postgres: it is deleted after 30 days.
2. In Render open your web service, then **Environment**, then add a variable `DATABASE_URL` with that connection string. Save; Render redeploys.
3. In the Render **Logs** you should see `Permanent storage ON`. Also `https://<your-app>.onrender.com/api/health` shows `"permanent_storage": true`,
   and the app's **Settings** page shows a green "stored permanently" note.
4. Test it: create an account, train a model, then in Render choose **Manual Deploy, Restart**. Sign in again: the account and model are still there.

Notes: accounts created *before* this change were already lost on Render and must be created again once. Run a single instance of the app (the free plan does this).
Without `DATABASE_URL` (for example on your own computer) the app works exactly as before using local files in `data/`.
`python tests/simulate_restart.py` proves the restore logic without needing a database.
