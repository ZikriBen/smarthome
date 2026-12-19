"""MCP tool registration grouped by capability domain."""

from . import (cal, docker, files, google_workspace, groceries, hapoalim, host, jellyfin, maps,
               pricewatch, searchgram, super_hist, uptime_kuma)
from . import shabbat   # shabbat-r1
from . import approvals as mcp_approvals


def register_all(mcp, client):
    for module in (host, docker, uptime_kuma, searchgram, jellyfin, google_workspace,
                   files, maps, groceries, super_hist, hapoalim, cal, pricewatch, shabbat,
                   mcp_approvals):
        module.register(mcp, client)
