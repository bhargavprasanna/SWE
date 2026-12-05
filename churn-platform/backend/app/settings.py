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


def _device(path) -> int:
    return os.stat(path).st_dev


def _hosted() -> bool:
    """Running inside a container or on a known hosting platform (not on a developer's own machine)."""
    return Path("/.dockerenv").exists() or any(env(k) for k in
           ("RENDER", "RENDER_SERVICE_ID", "DYNO", "FLY_APP_NAME", "RAILWAY_ENVIRONMENT", "KUBERNETES_SERVICE_HOST", "K_SERVICE"))


def storage_status() -> dict:
    """Will accounts, models and uploads survive a restart?

    On hosts such as Render the container's own filesystem is erased on every restart, redeploy and idle sleep.
    Only a mounted disk/volume survives. We are on temporary storage when we run inside a container or a
    known host AND the data folder is on the same device as "/" (not a separately mounted volume).
    """
    p = data_dir()
    try:
        separate = _device(p) != _device("/")
    except OSError:
        separate = True
    temporary = _hosted() and not separate and not env_bool("STORAGE_IS_PERSISTENT")
    return {"persistent": not temporary, "path": str(p),
            "warning": None if not temporary else
            "This server is using temporary storage. Accounts, models and results are erased every time it restarts, redeploys "
            "or goes to sleep, so you would have to register again. The person who runs this site must attach a persistent "
            "disk (on Render: Disks, mount path /data, with DATA_DIR=/data) and then register once more."}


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
