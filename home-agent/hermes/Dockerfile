FROM nousresearch/hermes-agent:latest@sha256:d4da4a40cd7a28aba983775d9fd31d94cbf153eeb0cb9e844d6d0f612b7c24db

USER root

# The base image deliberately omits packet-filtering tools. They are used only
# by the entrypoint below, before Hermes and Chromium start.
RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends iptables \
    && rm -rf /var/lib/apt/lists/*

# Every COPY pins its mode: COPY keeps the build-context file mode, and a checkout or
# `git apply` under umask 077 leaves 0600 files that the non-root gateway user cannot
# read ("Permission denied: .../telegram/adapter.py" -> "No adapter available for telegram").
# --chmod needs BuildKit (the default builder of `docker compose build` / Docker >= 23).
COPY --chmod=0755 entrypoint-network-guard.sh /usr/local/bin/hermes-network-guard
COPY --chmod=0644 telegram-adapter.py /opt/hermes/plugins/platforms/telegram/adapter.py
# Approval state machine (buttons + chat replies), imported by the adapter above.
COPY --chmod=0644 cc_approvals.py /opt/hermes/plugins/platforms/telegram/cc_approvals.py
# pricewatch r7: price alerts poller (Command Center outbox -> Ben's DM), imported by the adapter above.
COPY --chmod=0644 cc_price_alerts.py /opt/hermes/plugins/platforms/telegram/cc_price_alerts.py
# otp-relay core (also loaded as a Hermes plugin from /opt/data/plugins), imported by the adapter's early
# forward-bot intercept, which must run before the adapter's auth gate.
COPY --chmod=0644 plugins/otp-relay/__init__.py plugins/otp-relay/otp_inbox.py plugins/otp-relay/clock_context.py plugins/otp-relay/relay_health.py /opt/hermes/plugins/platforms/telegram/otp_relay/
# Belt and braces (any builder, any host modes): world-readable plugin tree, then fail the
# BUILD, not the bot, if anything the runtime user loads is still unreadable.
RUN chmod 0755 /usr/local/bin/hermes-network-guard \
    && chmod -R a+rX /opt/hermes/plugins/platforms/telegram \
    && bad="$(find /opt/hermes/plugins /usr/local/bin/hermes-network-guard \( -type f ! -perm -0004 \) -o \( -type d ! -perm -0005 \))" \
    && if [ -n "$bad" ]; then echo "unreadable for the runtime user: $bad" >&2; exit 1; fi

ENTRYPOINT ["/usr/local/bin/hermes-network-guard"]
