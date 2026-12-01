"""Configuration. Reads environment variables, and an optional .env file
(simple KEY=VALUE lines) so students don't need extra packages."""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(os.path.join(BASE_DIR, ".env"))

# "sqlite" = zero-setup demo mode.  "mysql" = real MySQL + your stored procedures.
DB_BACKEND = os.getenv("DB_BACKEND", "sqlite").lower()
SQLITE_PATH = os.getenv("SQLITE_PATH", os.path.join(BASE_DIR, "bbdms.sqlite3"))

MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "BLOOD_BANK_MANAGEMENT")

SECRET_KEY = os.getenv("SECRET_KEY", "change-me-for-real-deployments")
# Shows demo accounts + one-click login on the home page. Turn off outside a demo.
DEMO_MODE = os.getenv("DEMO_MODE", "1") == "1"
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "demo123")

PORT = int(os.getenv("PORT", "5000"))
DONATION_GAP_DAYS = 90
NOTIFICATION_EXPIRY_HOURS = 24
