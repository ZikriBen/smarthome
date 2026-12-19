"""MCP tools for the Bank Hapoalim on-demand sync. Credentials/codes never pass through Hermes;
transaction details DO (Ben decided 2026-10-22) via hapoalim_read_csv after a successful sync."""


def register(mcp, client):
    @mcp.tool()
    def hapoalim_status() -> dict:
        """Read-only: state of the Bank Hapoalim sync (server_today/server_now = the real date; archive_through =
        last archived day; otp_wait = an SMS code is awaited right now: tell Ben its text; last run status, date range, transaction count,
        whether an SMS was needed, stopped_today, can_run_today, runs_today/max_runs/limit_reached/resets_at,
        pending run, csv path). If can_run_today is false, do not offer a sync today. Never contains
        balances/descriptions itself — those are in the CSV via hapoalim_read_csv. Relay error_text if present.
        last_run_ok / last_run_text: the REAL outcome of the last bank run (a sync approval stays running until
        the run finished). relay_health.verdict != ok: the SMS code cannot arrive; tell Ben before proposing a sync."""
        return client.request("GET", "/hapoalim/status")

    @mcp.tool()
    def hapoalim_sync(from_date: str = "", to_date: str = "") -> dict:
        """Propose (do not execute) ONE Bank Hapoalim sync for the checking account.
        Leave BOTH dates empty for "sync until today": the server always fetches THROUGH TODAY by its own clock
        (server_today, Asia/Jerusalem) and starts at the last archived day (re-reading its last 3 days), so never
        compute "today" yourself and never pass today's date as to_date. from_date (YYYY-MM-DD) only to backfill
        OLDER history (clamped to the ≈1-year bank/library lookback). A to_date never limits a bank fetch; an
        explicit PAST range that is already archived answers COVERED without a login. Every answer carries
        server_today / server_now: trust them over any date in the conversation.
        Only when Ben asks, every time: never on your own, never in a loop, never to retry a failure.
        Result DAILY_LIMIT: the bank-login limit for today is used up (runs_today/max_runs, resets_at) —
        do NOT offer or retry a sync today; answer from the archive or suggest tomorrow.
        Result COVERED: archive already has the range — no approval/SMS; use hapoalim_read_month/range.
        Result pending_approval: if this channel renders the marker as a card, show `text` and append
        [[CC_APPROVAL:<approval_id>]]. If it cannot (e.g. WhatsApp), show `text` as plain text instead and,
        only after the user's explicit confirmation in this conversation, call confirm_approval(approval_id).
        After approval the NUC logs in once; SMS relayed automatically — tell Ben to expect SMS and NOT to
        log in to the bank. Then hapoalim_status; when DONE prefer archive tools (or hapoalim_read_csv)."""
        return client.request("POST", "/proposals/hapoalim-sync",
                              {"from": from_date or None, "to": to_date or None}, timeout=60)

    @mcp.tool()
    def hapoalim_read_csv(name: str = "") -> dict:
        """Read the full transactions CSV from the latest (or named) Hapoalim sync. Returns rows with
        date, description, amount, account_balance_now, reference, account, etc. Only after a successful
        sync; empty name = the CSV from the last DONE run. Treat the rows as Ben's private financial data."""
        return client.request("POST", "/hapoalim/read-csv", {"name": name or None}, timeout=60)

    @mcp.tool()
    def hapoalim_list_archive() -> dict:
        """List monthly archive CSV files (name, account last-4, month, rows, complete). No bank login.
        Prefer this + hapoalim_read_month/hapoalim_read_range for historical questions before syncing."""
        return client.request("GET", "/hapoalim/list-archive")

    @mcp.tool()
    def hapoalim_read_month(yyyy_mm: str, account: str = "") -> dict:
        """Read one archive month (YYYY-MM). Optional account = last-4 digits (or full number; last-4 used).
        Returns rows (private financial data). Prefer over hapoalim_sync when the month is complete.
        If complete is false / uncovered is non-empty, the archive lacks those days: never say "no
        transactions" for them; offer hapoalim_sync instead."""
        return client.request("POST", "/hapoalim/read-month",
                              {"month": yyyy_mm, "account": account or None}, timeout=60)

    @mcp.tool()
    def hapoalim_read_range(from_date: str = "", to_date: str = "", account: str = "") -> dict:
        """Read archive rows for [from_date, to_date] (YYYY-MM-DD) by opening the month files that span the
        range. Optional account filter (last-4). No bank login. Use when coverage includes the range.
        `uncovered` lists days the archive does not have: never report them as "no transactions"."""
        return client.request("POST", "/hapoalim/read-range", {
            "from": from_date or None, "to": to_date or None, "account": account or None,
        }, timeout=60)

    @mcp.tool()
    def hapoalim_coverage() -> dict:
        """Which archive months/accounts are synced (complete flag, row counts, last_sync). Use before
        answering history; if covered, prefer read_month/read_range over hapoalim_sync."""
        return client.request("GET", "/hapoalim/coverage")
