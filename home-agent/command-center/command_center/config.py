"""Runtime configuration shared by Command Center integrations."""

import os
from pathlib import Path

TOKEN = os.environ["COMMAND_CENTER_TOKEN"]
CALLBACK_TOKEN = os.environ.get("COMMAND_CENTER_CALLBACK_TOKEN", "")
# pricewatch r1: narrow token held by pricewatch-worker; valid ONLY on POST /v1/notify/price (empty = route closed to it).
PRICE_NOTIFY_TOKEN = os.environ.get("COMMAND_CENTER_PRICE_NOTIFY_TOKEN", "")
# 0028 expenses-classify: the kit-only write token (env_file of this service only; never in hermes / command-center-mcp).
# Stripped of ASCII whitespace only (identical on the kit side); < 32 bytes = writes disabled (503 writes_disabled).
EXPENSES_WRITE_TOKEN = os.environ.get("COMMAND_CENTER_EXPENSES_WRITE_TOKEN", "").strip(" \t\r\n\x0b\x0c")

KUMA_URL = os.environ.get("UPTIME_KUMA_URL", "").rstrip("/")
KUMA_API_KEY = os.environ.get("UPTIME_KUMA_API_KEY", "")
BROWSER_URL = os.environ.get("TELEGRAM_BROWSER_URL", "").rstrip("/")
DOWNLOADER_URL = os.environ.get("TELEGRAM_DOWNLOADER_URL", "").rstrip("/")
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "").rstrip("/")
JELLYFIN_API_KEY = os.environ.get("JELLYFIN_API_KEY", "")

DATABASE_PATH = Path("/data/command-center.sqlite3")
ATTACHMENTS_PATH = Path("/attachments").resolve()
WORKSPACE_PATH = Path("/workspace").resolve()
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TEXT_BYTES = 512 * 1024

GOOGLE_CLIENT_SECRET = Path("/google/client-secret.json")
GOOGLE_TOKEN = Path("/data/google-token.json")
GOOGLE_REDIRECT_URI = "http://localhost:8766/"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events.owned",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]
# Google Tasks (grocery list) uses its OWN token so Calendar/Gmail never depend on the
# tasks scope: a missing or revoked Tasks grant can't break their refresh.
GOOGLE_TASKS_TOKEN = Path("/data/google-tasks-token.json")
GOOGLE_TASKS_SCOPES = ["https://www.googleapis.com/auth/tasks"]
GROCERY_TASKLIST = os.environ.get("GROCERY_TASKLIST", "קניות")
GROCERY_LIST_BACKEND = os.environ.get("GROCERY_LIST_BACKEND", "tasks")  # legacy store only: tasks | local
# Shopping list v2: GROCERY_LIST_STORE=json (default; read by groceries.setup()) | legacy (the Tasks flow above).
# Group of shopping.json + snapshots (0640) so Ben (uid/gid 1000 on the host) can read/back them up without sudo.
GROCERY_FILE_GID = int(os.environ.get("GROCERY_FILE_GID", "1000"))
