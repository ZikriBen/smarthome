"""MCP transport launcher for Command Center tools.

Package A: inbound Bearer authentication for /mcp (fail-closed, per-client tokens
loaded from MCP_CLIENT_TOKENS_FILE, hot reload on file change) and optional extra
allowed Host values from MCP_EXTRA_ALLOWED_HOSTS (added to, never replacing,
"command-center-mcp:8000").
"""

import hmac
import json
import logging
import os
import re
import stat as stat_module
import threading

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from starlette.requests import Request

from command_center.mcp_tools import register_all
from command_center.mcp_tools.client import CommandCenterClient

log = logging.getLogger("command_center_mcp.auth")

BASE_ALLOWED_HOSTS = ["command-center-mcp:8000"]
TOKENS_FILE_ENV = "MCP_CLIENT_TOKENS_FILE"
EXTRA_HOSTS_ENV = "MCP_EXTRA_ALLOWED_HOSTS"

# "Bearer" + one or more spaces/tabs + token. Extra segments, empty tokens and
# other schemes are rejected before any comparison.
_BEARER_RE = re.compile(rb"[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+([^ \t\r\n]+)")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_MIN_TOKEN_LEN = 16
_HOST_RE = re.compile(r"^[A-Za-z0-9._\-\[\]:]+$")


def parse_extra_allowed_hosts(raw):
    """Return extra host[:port] entries. Wildcards and odd entries are dropped (logged)."""
    extras = []
    for item in (raw or "").split(","):
        entry = item.strip()
        if not entry:
            continue
        if "*" in entry or not _HOST_RE.match(entry):
            log.error("%s: rejected an entry (wildcards, spaces, slashes are not allowed); "
                      "Host protection stays strict", EXTRA_HOSTS_ENV)
            continue
        if entry not in extras:
            extras.append(entry)
    return extras


def build_allowed_hosts(environ=None):
    environ = os.environ if environ is None else environ
    hosts = list(BASE_ALLOWED_HOSTS)
    for entry in parse_extra_allowed_hosts(environ.get(EXTRA_HOSTS_ENV)):
        if entry not in hosts:
            hosts.append(entry)
    return hosts


def parse_tokens_text(text):
    """Parse 'label:token' lines. Returns a tuple of (label, token_bytes). Never logs values."""
    entries = []
    seen_labels = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            log.warning("tokens file line %d: malformed (no ':'), ignored", lineno)
            continue
        label, token = stripped.split(":", 1)
        label, token = label.strip(), token.strip()
        if not label or not token:
            log.warning("tokens file line %d: empty label or token, ignored", lineno)
            continue
        if not _LABEL_RE.match(label):
            log.warning("tokens file line %d: invalid label, ignored", lineno)
            continue
        if len(token) < _MIN_TOKEN_LEN or any(ch.isspace() for ch in token):
            log.warning("tokens file line %d (label %s): token too short or contains whitespace, ignored",
                        lineno, label)
            continue
        if label in seen_labels:
            log.warning("tokens file line %d: duplicate label %s, ignored", lineno, label)
            continue
        seen_labels.add(label)
        entries.append((label, token.encode("utf-8")))
    return tuple(entries)


class TokenStore:
    """Loads client tokens from a file and reloads when the file changes.

    Fail-closed: unset path, missing/unreadable/non-regular file, or no valid
    entries => no tokens => every request is rejected.
    """

    def __init__(self, path):
        self.path = (path or "").strip()
        self._lock = threading.Lock()
        self._sig = None
        self._entries = ()
        self._state = None  # last logged state, to avoid log spam
        if not self.path:
            log.error("%s is not set: inbound auth fails closed (all requests 401)", TOKENS_FILE_ENV)
        else:
            # Eager load at startup so the state ("tokens file loaded: N client(s): ..."
            # or the fail-closed reason) is in the log before the first request.
            # Still fail-closed, and every request still re-checks the file (hot reload).
            with self._lock:
                self._current()

    def _log_state(self, state):
        if state != self._state:
            self._state = state
            if state == "ok":
                log.info("tokens file loaded: %d client(s): %s", len(self._entries),
                         ",".join(label for label, _ in self._entries))
            else:
                log.error("tokens file %s: inbound auth fails closed (all requests 401)", state)

    def _current(self):
        if not self.path:
            return ()
        try:
            st = os.stat(self.path)
            if not stat_module.S_ISREG(st.st_mode):
                raise OSError("not a regular file")
        except (OSError, ValueError):
            self._sig = None
            self._entries = ()
            self._log_state("missing or unreadable")
            return ()
        sig = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino, st.st_dev)
        if sig != self._sig:
            try:
                with open(self.path, "r", encoding="utf-8-sig") as fh:
                    text = fh.read()
            except (OSError, UnicodeDecodeError):
                self._sig = None
                self._entries = ()
                self._log_state("missing or unreadable")
                return ()
            self._entries = parse_tokens_text(text)
            self._sig = sig
            self._state = None if self._entries else self._state
        self._log_state("ok" if self._entries else "has no valid tokens")
        return self._entries

    def match(self, presented):
        """Return the label for a valid token, else None. Compares against every token."""
        with self._lock:
            entries = self._current()
        found = None
        for label, token in entries:
            if hmac.compare_digest(presented, token) and found is None:
                found = label
        return found


def _bearer_token(scope):
    values = [v for (k, v) in scope.get("headers", []) if k.lower() == b"authorization"]
    if len(values) != 1:
        return None
    m = _BEARER_RE.fullmatch(values[0].strip(b" \t"))
    if not m:
        return None
    return m.group(1)


async def _send_401(send):
    body = json.dumps({"error": "unauthorized"}).encode("utf-8")
    await send({"type": "http.response.start", "status": 401, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"www-authenticate", b"Bearer"),
        (b"cache-control", b"no-store"),
    ]})
    await send({"type": "http.response.body", "body": body})


class InboundAuthMiddleware:
    """Pure ASGI middleware placed OUTSIDE the MCP app.

    Order per HTTP request:
      1. transport security (same TransportSecurityMiddleware/settings as the SDK):
         bad Content-Type on POST -> 400, foreign/missing Host -> 421, bad Origin -> 403
      2. Bearer check -> 401
      3. the MCP app (which re-runs its own identical transport security check)
    Only the lifespan scope passes straight through, so the session manager starts.
    Any other non-HTTP scope (e.g. websocket) is closed without reaching the app.
    """

    def __init__(self, app, security_settings, token_store):
        self.app = app
        self._security = TransportSecurityMiddleware(security_settings)
        self._store = token_store

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # No unauthenticated pass-through for websocket or unknown scopes.
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        request = Request(scope)  # headers only; the body stays untouched
        error = await self._security.validate_request(request, is_post=request.method == "POST")
        if error is not None:
            await error(scope, receive, send)
            return
        presented = _bearer_token(scope)
        label = self._store.match(presented) if presented is not None else None
        if label is None:
            await _send_401(send)
            return
        scope.setdefault("state", {})["mcp_client_label"] = label
        await self.app(scope, receive, send)


_security_settings = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=build_allowed_hosts(),
)

mcp = FastMCP(
    "Home Command Center",
    host="0.0.0.0",
    stateless_http=True,
    transport_security=_security_settings,
)
register_all(mcp, CommandCenterClient())

# The tokens are loaded at import, before uvicorn configures logging. Attach a
# stderr handler to this module's logger so the startup state is always logged
# (labels and counts only, never token values).
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

token_store = TokenStore(os.environ.get(TOKENS_FILE_ENV))
app = InboundAuthMiddleware(mcp.streamable_http_app(), _security_settings, token_store)


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host=mcp.settings.host, port=mcp.settings.port,
                log_level=mcp.settings.log_level.lower())
