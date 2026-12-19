"""MCP tool to resolve a pending approval from a channel that cannot render a
[[CC_APPROVAL:<id>]] marker as a tappable card (e.g. a plain-text channel like WhatsApp)."""


def register(mcp, client):
    @mcp.tool()
    def confirm_approval(approval_id: str) -> dict:
        """Approve one pending proposal (from season_propose_queue, any propose_* tool, or a
        *_cart_add/set_qty/remove style write) by its exact approval_id. Use this ONLY on a channel
        that cannot render the [[CC_APPROVAL:<id>]] marker as a card: first show the proposal's own
        text/card_he summary as plain text and get the user's explicit yes in THIS conversation,
        then call this tool with that approval_id. On a channel that DOES render cards, do nothing —
        the card's own button performs the approval; do not also call this tool there.
        Idempotent: a repeat call on an already-decided id returns the recorded outcome again, never
        repeats the action. status 'unknown': no such approval. status 'expired': its ~15 minute
        window passed; ask the user again from scratch. Never invent or guess an approval_id — use
        only one just returned to you in this conversation."""
        return client.request("POST", f"/approvals/{approval_id}/approve", {"via": "agent"})
