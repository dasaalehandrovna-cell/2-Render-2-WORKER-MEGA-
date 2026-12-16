# Mini App independent edition (2.7.105), official rclone with MEGA.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    MALLOC_ARENA_MAX=2

# Avoid the reserved environment key RCLONE_VERSION: rclone interprets that key
# as the boolean --version option and fails parsing a release number.
ARG RCLONE_RELEASE=1.75.2
ARG TARGETARCH=amd64
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl unzip openssl \
    && case "$TARGETARCH" in amd64|arm64) ;; *) echo "Unsupported architecture: $TARGETARCH" >&2; exit 1;; esac \
    && curl -fsSL --retry 3 --connect-timeout 20 \
       "https://downloads.rclone.org/v${RCLONE_RELEASE}/rclone-v${RCLONE_RELEASE}-linux-${TARGETARCH}.zip" -o /tmp/rclone.zip \
    && unzip -p /tmp/rclone.zip "rclone-v${RCLONE_RELEASE}-linux-${TARGETARCH}/rclone" > /usr/local/bin/rclone \
    && chmod 0755 /usr/local/bin/rclone \
    && rm -f /tmp/rclone.zip \
    && env -u RCLONE_VERSION rclone version \
    && env -u RCLONE_VERSION rclone config providers | python -c "import json,sys; p=json.load(sys.stdin); assert any(x.get('Name','').lower()=='mega' for x in p), 'MEGA_BACKEND_MISSING'; print('RCLONE_MEGA_BACKEND_OK')" \
    && rm -rf /var/lib/apt/lists/*

# Official Debian 12 MEGAcmd. Installed but never started in RCD/CLI mode.
RUN case "$TARGETARCH" in amd64|arm64) ;; *) exit 1;; esac \
    && curl -fsSL --retry 3 --connect-timeout 20 \
       "https://mega.nz/linux/repo/Debian_12/${TARGETARCH}/megacmd-Debian_12_${TARGETARCH}.deb" -o /tmp/megacmd.deb \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /tmp/megacmd.deb \
    && command -v mega-cmd-server && command -v mega-login && command -v mega-put \
    && command -v mega-get && command -v mega-ls && command -v mega-mv \
    && command -v mega-version && command -v mega-mkdir && command -v mega-whoami && command -v mega-quit \
    && rm -f /tmp/megacmd.deb && rm -rf /var/lib/apt/lists/* \
    && echo MEGACMD_BINARY_PREFLIGHT_OK

WORKDIR /app
# Strict runtime allowlist: do not copy unrelated Python files from mixed repositories.
# Release test verifies this list against the clean source and exercises a dirty build context.
COPY bot.py business_export.py fast_engine.py mini_app.py mini_migration.py mini_group.py mini_recovery.py mini_diag.py critical_recovery.py critical_sql.py finance_business.py finance_parser.py \
     forwarding_handlers.py forwarding_sql.py forwarding_ui.py google_auto.py google_live.py \
     google_menu.py google_sheets.py google_technical.py google_weekly.py google_visual.py mega_backup.py \
     mega_cmd.py mega_rc.py mega_restore_v275.py panel_ui.py peer_keepalive.py \
     peer_watchdog.py render_memory.py reminder_bridge.py reminder_backup.py restore.py storage.py tenant_auth.py \
     ui.py usd_rate.py requirements.txt ./
COPY mini_assets/ ./mini_assets/
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m compileall -q . \
    && python -c "import ast, importlib; from pathlib import Path; [ast.parse(p.read_text('utf-8'), filename=str(p), feature_version=(3,11)) for p in sorted(Path('.').glob('*.py'))]; [importlib.import_module(p.stem) for p in sorted(Path('.').glob('*.py'))]; from mini_migration import source_catalog, reminder_file, transform; print('BUILD_PREFLIGHT_OK_2799_MINI_APP')"
RUN python -c "from mega_rc import local_preflight; local_preflight()"
EXPOSE 10000
CMD ["python", "-u", "bot.py"]
