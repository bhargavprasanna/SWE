# Setup, deployment and Android app (v5)

The full step-by-step version, with screenshots-free click paths, is the PDF **Deployment_and_APK_Guide.pdf** delivered with this project. Summary:

## Keys you need
| Setting (`backend/.env`) | Needed? | Purpose |
|---|---|---|
| `SECRET_KEY` | yes | signs sign-in tokens |
| `SMTP_*` (Gmail App Password) | optional | only a short alert summary by email when your username is an email address |
| `GROQ_API_KEY` | optional | nicer wording of drafts and answers to questions; works without |
| `ADMIN_USERS`, `COMPANY_NAME` | optional | usernames that are administrators; sign-off on drafts (default: the sender's name) |
| `DATABASE_URL` | recommended on Render free | free external Postgres that keeps accounts when the server's files are erased |

## Run locally
`./scripts/setup.sh`, edit `backend/.env`, `./scripts/start.sh`, open http://localhost:8000. (Windows: `.\scripts\setup.ps1`, `.\scripts\start.ps1`.)

## Deploy
Render: push to GitHub, New, Blueprint, pick the repository (uses `render.yaml`), fill the environment values, deploy. The blueprint uses a paid instance with a disk so data survives restarts. Docker anywhere: `docker compose up -d --build` behind HTTPS.

## Android app
GitHub: Actions, *Build Android APK*, Run workflow, enter your https server address, download the `churn-platform-apk` artifact. Or open the `android` folder in Android Studio and Build, Build APK(s). The app is a wrapper around your deployed site, so the server must be online.
