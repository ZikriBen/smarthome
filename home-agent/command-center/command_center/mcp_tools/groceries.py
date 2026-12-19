"""MCP tools for the household grocery list, the weekly basket (Super-Hist first) and cart links. Never orders or pays; a Super-Hist cart change happens only through one chat approval."""

from typing import Literal


def register(mcp, client):
    @mcp.tool()
    def grocery_add_item(text: str) -> str:
        """Add items to the shared shopping list (same list as the web screen) from free Hebrew text (comma/newline separated, optional quantities like '2 מלפפון'). Pass the user's words as-is; never ask brand/size questions; defaults are applied server-side. Re-adding keeps the larger quantity (to lower: grocery_remove, then add); re-adding a checked item puts it back on the list."""
        return client.request("POST", "/grocery/add", {"text": text})["text"]

    @mcp.tool()
    def grocery_list(show_checked: bool = False) -> str:
        """Show the shopping list: items to buy (numbered); show_checked=true also lists the items already checked as bought."""
        payload = {"show_checked": True} if show_checked else {}
        return client.request("POST", "/grocery/list", payload)["text"]

    @mcp.tool()
    def grocery_check(item: str) -> str:
        """Mark one item as bought ("קניתי X"): it stays on the list, struck through, until grocery_clear_checked. By name, alias, partial name, or 1-based index of the to-buy list. Undo = grocery_uncheck."""
        return client.request("POST", "/grocery/check", {"item": item})["text"]

    @mcp.tool()
    def grocery_uncheck(item: str) -> str:
        """Put a checked item back on the to-buy list ("עוד פעם X", "לא קניתי X", re-buy). By name (fuzzy among the checked items), id, or 1-based index of the checked list."""
        return client.request("POST", "/grocery/uncheck", {"item": item})["text"]

    @mcp.tool()
    def grocery_remove(item: str) -> str:
        """Delete one item from the list entirely (checked or not) by name, alias, unique partial name, or 1-based index."""
        return client.request("POST", "/grocery/remove", {"item": item})["text"]

    @mcp.tool()
    def grocery_clear_checked(undo: bool = False) -> str:
        """Remove all checked (bought) items, keep the rest ("נקה מסומנים"). undo=true restores the last such clear."""
        return client.request("POST", "/grocery/clear-checked", {"undo": undo})["text"]

    @mcp.tool()
    def grocery_clear(undo: bool = False) -> str:
        """Empty the WHOLE list (e.g. after Ben says he ordered). Confirm with the user first. undo=true restores the last clear."""
        return client.request("POST", "/grocery/clear", {"undo": undo})["text"]

    @mcp.tool()
    def grocery_learn_preference(item: str, change: dict | str, reason: str = "",
                                 site: Literal["", "rami_levy", "shufersal"] = "") -> str:
        """Save a preference. item = product, or "כללי" for ALL items. change = Ben's short Hebrew phrase ("פרווה", "רק X", "בלי X", "מותג X", "מהדרין", "דמי משלוח רמי 29.90") or a dict with keys: require, exclude, brand, prefer, pack_preference, qty, size_min, size_max, pin, kashrut (mehadrin|badatz|none), note, delivery (require_any/exclude_words/brands also accepted). Global: item="כללי", change={"kashrut":"mehadrin"}. Unparsed text is saved as a note (not enforced); reply with the result text."""
        return client.request("POST", "/grocery/learn", {
            "item": item, "change": change, "reason": reason, "site": site or None})["text"]

    @mcp.tool()
    def grocery_preferences(action: Literal["list", "full", "update", "delete"] = "list",
                            index: int = 0, change: dict | str = "", undo: bool = False) -> str:
        """List/edit/delete preferences. "מה ההעדפות" → list; "העדפות מלאות"/"תאחד הכל" → full (+built-ins). "תמחק העדפה N" → delete index=N (undo=true restores); "תשנה העדפה N ל…" → update index=N change=... Add new ones with grocery_learn_preference."""
        payload = {"action": action, "undo": undo, "full": action == "full"}
        if index:
            payload["index"] = index
        if change not in ("", None):
            payload["change"] = change
        return client.request("POST", "/grocery/preferences", payload)["text"]

    @mcp.tool()
    def grocery_cart(sites: Literal["weekly", "both", "rami_levy", "shufersal"] = "weekly",
                     choices: dict | None = None, build_super_hist_cart: bool = False) -> dict:
        """"תכין עגלה"/"איפה זול": weekly = הסופר החברתי first, the rest at ONE cheaper store (Rami/Shufersal), read-only (~4 min). build_super_hist_cart=true only when Ben asks to fill the Super-Hist cart: ONE batched approval, never an order. Returns {run_id, eta_seconds}: ack in one line, schedule `in 3m` grocery_cart_status(run_id, wait_seconds=90). run_id null: send `message`. choices={"<item>": {"super_hist": "<id>"}} = your pick for needs_choice, this run only."""
        payload = {"sites": sites}
        if choices:
            payload["choices"] = choices
        if build_super_hist_cart:
            payload["build_super_hist_cart"] = True
        return client.request("POST", "/grocery/cart", payload)

    @mcp.tool()
    def grocery_cart_status(run_id: str, wait_seconds: int = 0) -> dict:
        """Check a grocery_cart job (running/done/failed). needs_choice non-empty: choose per SOUL and rerun with choices; send only the final message. Send `message` VERBATIM (never rebuild URLs; '---' = separate parts). super_hist_cart.status pending_approval: card channel -> end with [[CC_APPROVAL:<approval_id>]]; plain-text (e.g. WhatsApp) -> confirm_approval(approval_id) after explicit confirmation. Either way the cart result posts to the household chat after approval. Super-Hist login is automatic (one try, ≤3 min); super_hist_login failed: relay the message, no retry."""
        wait_seconds = max(0, min(int(wait_seconds), 90))
        return client.request("POST", "/grocery/cart-status",
                              {"run_id": run_id, "wait_seconds": wait_seconds},
                              timeout=wait_seconds + 30)
