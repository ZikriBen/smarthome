# Hermes ↔ Home Assistant MCP (ops note)

Short operator note after the Nov 9 guard change. No secrets or env values.

## Paths
- Live guard (not under git): `/opt/pricewatch-stageb/deploy/hermes-network-guard.sh`
- Repo snapshot copy: `home-agent/pricewatch-guard/hermes-network-guard.sh`
- The repo copy is a snapshot only and must be re-synced manually after live edits.

## 1. Architecture
Hermes container network namespace → `HERMES_EGRESS_GUARD` allows `172.29.0.1/32` TCP `18123` **before** the `172.16.0.0/12` REJECT (all sources/interfaces in that netns, including hermes-live-kit) → host `ha-forward-hermes` socat on `172.29.0.1:18123` → HA VM `192.168.122.119:8123` MCP Server.

## 2. Hermes MCP config key names only
From staged package `ha-mcp-a36db7d0` / `home_assistant.yaml` (names only; no values):

- top-level map key: `mcp_servers`
- server entry key: `home_assistant`
- fields: `enabled`, `url`, `headers`, `strict_redirect_headers`
- header key: `Authorization`
- dotenv variable name referenced by config: `HA_MCP_TOKEN`

Anything else (transport pins, alternate header names, config file path on disk) = UNKNOWN from this note.

## 3. Install from scratch (short)
1. Deploy/enable `ha-forward-hermes` so `172.29.0.1:18123` forwards to the HA MCP endpoint.
2. Ensure Hermes dotenv defines `HA_MCP_TOKEN` (name only here; set value privately).
3. Insert the `mcp_servers.home_assistant` entry into Hermes config (approved apply path).
4. Patch live guard source INPLACE: one ACCEPT for `172.29.0.1/32` TCP `18123` immediately before the `172.16.0.0/12` REJECT; preserve inode/owner/mode; then manually refresh the repo snapshot copy if desired.
5. Stop/remove kit if running (`--rm`), restart the **same** Hermes once, then re-up kit.
6. Verify (section 5).

## 4. Kit re-up after every Hermes restart
Kit uses `network=container:<Hermes>`, so a Hermes restart needs a fresh kit start with the normal private four-line handoff.

Cached `up.sh` reads credentials via its own helpers and pipes four lines into `docker run -i`; it does not consume that handoff from the script stdin.

Ben actually ran:

```bash
cd ~/hermes-live-kit && ./up.sh --no-test-prompt
```

## 5. Verification
- One unauthenticated GET from the Hermes netns to `http://172.29.0.1:18123/api/` expecting HTTP `401`.
- One real HA entity question from Ben; compare to HA.
- Nov 9: INFO registration-line check returned UNKNOWN, so the entity question is the live proof.

## 6. Rollback
1. Quiesce/remove kit first.
2. INPLACE remove the single ACCEPT line from the live guard (preserve inode; no `sed -i`).
3. Restart the same Hermes once.
4. Re-up kit with the normal command above.
5. Manually refresh or revert the repo snapshot copy if it was updated.

## 7. Lessons learned
- Go template `len` on null `HostConfig.Binds` / `Config.Labels` breaks `docker inspect` templates.
- Wait until the kit container ID is fully gone before backup/edit.
- Live guard ownership/mode observed: `ben:ben` `755`.
- No backup file remained from the Nov 9 change.
