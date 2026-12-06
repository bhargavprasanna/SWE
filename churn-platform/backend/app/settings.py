"""All configuration comes from environment variables (loaded from backend/.env)."""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv()  # also honour a .env in the working directory


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).lower() in {"1", "true", "yes", "on"}


def data_dir() -> Path:
    p = Path(env("DATA_DIR", str(Path(__file__).resolve().parents[2] / "data")))
    p.mkdir(parents=True, exist_ok=True)
    return p


MAX_UPLOAD_MB = env_int("MAX_UPLOAD_MB", 25)

# Adjustable at runtime from the Settings tab (stored in the database).
DEFAULT_CONFIG = {
    "high_threshold": 0.60,    # score >= this -> High risk
    "medium_threshold": 0.35,  # score >= this -> Medium risk
    "alert_threshold": 0.60,   # customers at/above this trigger alerts
    "drift_threshold": 0.15,   # alert if mean score moves more than this vs training
    "max_retries": 3,
    "email_batch_limit": 200,  # safety cap per send action
    "auto_offers": 0,          # 1 = draft offers automatically for at-risk customers after each prediction (sending still needs approval)
    "auto_retrain": 0,         # 1 = retrain automatically (schedule or drift) when newer labelled training data exists
    "retrain_days": 0,         # retrain check interval in days; 0 = no schedule
    "crm_auto_push": 0,        # 1 = push scores and alerts to the connected CRM after each prediction
}
