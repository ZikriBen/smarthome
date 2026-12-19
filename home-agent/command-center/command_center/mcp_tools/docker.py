def register(mcp, client):
    @mcp.tool()
    def docker_containers() -> list[dict]:
        """List Docker containers and their state. This is read-only."""
        return client.request("GET", "/docker/containers")

    @mcp.tool()
    def propose_docker_restart(container: str) -> dict:
        """Create, but do not execute, a Docker container restart proposal requiring human approval. On a card channel this requires an Approve button tap; on a plain-text channel (e.g. WhatsApp), show the proposal (container name) as plain text and call confirm_approval(approval_id) only after the user's explicit confirmation."""
        return client.request("POST", "/proposals/docker-restart", {"container": container})
