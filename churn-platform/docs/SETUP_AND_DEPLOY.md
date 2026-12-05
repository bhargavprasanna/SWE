# Setup, deployment and Android app (v6)

## The three secrets
Everything else has a default. Put these in `backend/.env` (locally) or in your host's environment settings.

| Setting | Purpose |
|---|---|
| `SECRET_KEY` | signs sign-in tokens (locally it is generated for you; on a server use a long random value, Render does it for you) |
| `GROQ_API_KEY` | the AI: column matching for the general AI, summaries, email drafts, the assistant. Without it the app still works on built-in fallbacks |
| `SMTP_PASSWORD` | email: sign-up confirmation, password reset, alert summaries, emails you send to yourself. Use a Gmail **App Password** |

Email also needs the sending address, `SMTP_USER=you@gmail.com`. That is not a secret. The host defaults to Gmail (`smtp.gmail.com`, port 587). Without a password, messages are saved to `DATA_DIR/outbox` instead of being sent.

The **first account** created on a server becomes its administrator (`ADMIN_EMAILS` is optional). There is no Google sign-in: accounts use a normal email and password.

## Why people can "lose" their account after closing the site (read this before deploying)
Accounts, models and results are stored in `DATA_DIR`. On Render, Fly, Railway and similar hosts the container's own disk is **erased on every restart, redeploy and idle sleep**. If `DATA_DIR` is not on a persistent disk, everything created since the last deploy disappears, and signing in says the email or password is wrong. (The original project also committed its `data/app.db` file to git, so every redeploy reset the database to an old snapshot.)

How to avoid it:
1. **Render:** use the included `render.yaml` (a paid *Starter* instance with a 1 GB disk mounted at `/data`, `DATA_DIR=/data`). The free plan cannot attach a disk, so it cannot keep users.
2. **Docker:** `docker compose up -d --build` already mounts a named volume at `/data`.
3. Never commit the `data/` folder (it is in `.gitignore`).

The app now checks this itself. If it runs on a host without a mounted disk it shows a red **"Accounts will not be kept on this server"** banner on the sign-in and register screens and inside the app, logs a warning at start-up, reports `persistent_storage: false` at `/api/health`, and tells a returning user why sign-in failed. If you are certain your storage persists and still see the banner, set `STORAGE_IS_PERSISTENT=true`.

## Run locally
`./scripts/setup.sh`, edit `backend/.env`, `./scripts/start.sh`, open http://localhost:8000. (Windows: `.\scripts\setup.ps1`, `.\scripts\start.ps1`.)

## Deploy
Render: push to GitHub, New, Blueprint, pick the repository (uses `render.yaml`), fill in `GROQ_API_KEY`, `SMTP_PASSWORD`, `SMTP_USER`, deploy. Docker anywhere: `docker compose up -d --build` behind HTTPS. The container fixes the ownership of a mounted disk and then runs as a non-root user.

## Android app
GitHub: Actions, *Build Android APK*, Run workflow, enter your https server address, download the `churn-platform-apk` artifact. Or open the `android` folder in Android Studio and Build, Build APK(s). The app is a wrapper around your deployed site, so the server must be online.
