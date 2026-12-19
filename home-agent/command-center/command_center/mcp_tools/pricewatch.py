"""MCP tools for the NEW price tracker (pricewatch r8.2, via Command Center). The old price_watch_status / price_quote /
propose_price_watch stay retired (a7-r6.1): these are new names on a new backend."""


def register(mcp, client):
    @mcp.tool()
    def pricewatch_status() -> dict:
        """Read-only: the items in Ben's price tracker (Amazon, AliExpress, ליאור חשמל) with their status, current
        price, target, direction, per-store counts, the AliExpress cap (max 20 items) and today's Israeli-store add
        budget. No store is fetched. status not_configured / unavailable: relay `text`, do not retry in a loop."""
        return client.request("GET", "/pricewatch/status")

    @mcp.tool()
    def propose_pricewatch_add(url: str, target_price: float = 0) -> dict:
        """Propose (do not execute) adding ONE product page to the price tracker, only when Ben asks. url = the https
        product page (Amazon / AliExpress / ליאור חשמל only); target_price optional (0 = none). Result
        pending_approval: if this channel renders cards, show `text` and append [[CC_APPROVAL:<approval_id>]]; if
        it cannot (e.g. WhatsApp), show `text` as plain text and call confirm_approval(approval_id) only after
        Ben's explicit confirmation. Either way it is added only after Ben approves.
        unsupported_store: list `allowed`. ALIEXPRESS_CAP: already 20 AliExpress items; Ben must remove one first.
        Never propose the same page twice, never in a loop."""
        return client.request("POST", "/proposals/pricewatch-add",
                              {"url": url, "target_price": target_price or None}, timeout=30)
