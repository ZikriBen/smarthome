"""Shared setup for the shopping list v2 tests (json store). Not a test module itself."""
import os
import re
import sqlite3
import sys
import tempfile
import threading
import types
from pathlib import Path
from unittest import mock

os.environ.setdefault("COMMAND_CENTER_TOKEN", "test")
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def fake_database():
    """The command_center.database stub other modules share, plus what importing api needs (tables + lock)."""
    db = sys.modules.get("command_center.database")
    if db is None:
        db = types.ModuleType("command_center.database")
        db.connection = sqlite3.connect(":memory:", check_same_thread=False)
        sys.modules["command_center.database"] = db
    if not hasattr(db, "approval_lock"):
        db.approval_lock = threading.Lock()
    src = (HERE / "command_center" / "database.py").read_text()
    src = "\n".join(line for line in src.splitlines() if "PATH" not in line and "sqlite3.connect" not in line)
    exec(src, {"connection": db.connection, "sqlite3": sqlite3, "threading": threading})
    return db


fake_database()
from command_center import groceries as g  # noqa: E402
from command_center import shopping  # noqa: E402


class JsonStoreMixin:
    """setUp: a temp DATA_DIR, GROCERY_LIST_STORE=json, g.setup(). tearDown: back to an unconfigured store."""
    gid = os.getgid()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"GROCERY_LIST_STORE": "json", "GROCERY_STATE_DIR": ""})
        self.env.start()
        self.gid_patch = mock.patch.object(g, "GROCERY_FILE_GID", self.gid)
        self.gid_patch.start()
        g.IMAGE_DEFAULTS = HERE / "grocery-defaults.yaml"
        g.DATA_DIR, g.STATE_DIR, g.REPORTS_DIR = self.root / "data", self.root / "data/state", self.root / "ws"
        g.DEFAULTS, g.USER_DEFAULTS = g.DATA_DIR / "defaults.yaml", g.DATA_DIR / "defaults.user.yaml"
        self.before_setup()
        g.setup()
        self.store = shopping.store()

    def before_setup(self):
        pass

    def tearDown(self):
        shopping.configure(None, None)
        self.gid_patch.stop()
        self.env.stop()
        self.tmp.cleanup()


def tool_text(route, payload=None):
    return route(payload or {}, {})["text"]


ID_RE = re.compile(r"^it_[0-9a-f]{12}$")
