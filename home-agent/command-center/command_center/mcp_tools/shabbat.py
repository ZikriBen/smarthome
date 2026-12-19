"""shabbat-r1: MCP tools for the Friday task list and the Hebrew date / zmanim (CC /v1/shabbat/hermes/* + /v1/jewish/day).
get_zmanim_and_hebrew_date is the SAME call the home screen uses (GET /v1/jewish/day). No chat messages are sent here or anywhere."""

import urllib.parse
from typing import Literal


def register(mcp, client):
    @mcp.tool()
    def shabbat_tasks_view() -> str:
        """Show this Friday's task list (מטלות לשישי): numbered items, ✓ = done, progress and candle-lighting time. On other days: the template."""
        return client.request("POST", "/shabbat/hermes/view", {})["text"]

    @mcp.tool()
    def shabbat_task_check(item: str) -> str:
        """Mark one Friday task done ("סיימתי X" / "עשיתי X"). By text, unique partial text, or 1-based number. Fridays only."""
        return client.request("POST", "/shabbat/hermes/check", {"item": item})["text"]

    @mcp.tool()
    def shabbat_task_uncheck(item: str) -> str:
        """Undo a done Friday task ("עוד לא X", "לא סיימתי X"). By text, unique partial text, or 1-based number."""
        return client.request("POST", "/shabbat/hermes/uncheck", {"item": item})["text"]

    @mcp.tool()
    def shabbat_template_edit(action: Literal["add", "remove", "rename", "move"], item: str,
                              new_text: str = "", position: int = 0) -> str:
        """Edit the fixed Friday task TEMPLATE (applies from the next Friday; today's list never changes). add item="..." ·
        remove item=<text|number> · rename item=<text|number> new_text="..." · move item=<text|number> position=<1-based>. Max 60 chars."""
        return client.request("POST", "/shabbat/hermes/template",
                              {"action": action, "item": item, "new_text": new_text, "position": position})["text"]

    @mcp.tool()
    def get_zmanim_and_hebrew_date(date: str = "") -> dict:
        """Hebrew date, holiday, upcoming holiday/Rosh Chodesh (7 days), weekly parasha, and zmanim (alot, netz, sof zman K"Sh GR"A,
        chatzot, shkia, tzeit, candle lighting, havdalah) from Home Assistant's Jewish calendar. date = YYYY-MM-DD (default today,
        Asia/Jerusalem). Netz/shkia/tzeit/candles/havdalah for any date (HA calendar); chatzot, daf yomi, issur melacha today only; alot/sof zman shma null unless HA has them; parasha only this week. ha_available=false: say the times
        are unavailable right now; never invent times. Today after tzeit hakochavim (after_tzeit=true) the Hebrew date and holidays
        are already those of the next Hebrew day (hebrew_day); date/weekday stay the civil day."""
        q = "?" + urllib.parse.urlencode({"date": date}) if date else ""   # encoded: a crafted value cannot add query params (CC validates the date)
        return client.request("GET", "/jewish/day" + q)
