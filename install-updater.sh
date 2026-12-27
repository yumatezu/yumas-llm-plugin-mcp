#!/usr/bin/env bash
# Install from a trusted main checkout as the non-root Docker operator.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
repo=$(pwd -P)
owner=$(id -un)
[[ $EUID -ne 0 && ! -f /.dockerenv ]] || { echo "Run as your regular Ubuntu user on the host"; exit 1; }
[[ $repo =~ ^/[A-Za-z0-9_./-]+$ && $owner =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] || exit 1
[[ $(git branch --show-current) == main && -z $(git status --porcelain --untracked-files=no) ]] || {
    echo "Use a clean main checkout. Keep local settings in .env and compose.override.yaml."; exit 1;
}
[[ -d state && ! -L state && -w state && ! -e state/update-request.json ]] || {
    echo "Check state directory ownership and cancel any old pending update before installing."; exit 1;
}
[[ $(docker compose --profile '*' config --services | sort | xargs) == "chatgpt claude hermes research" ]]
[[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/state"}}{{.Source}}{{end}}{{end}}' yumas-llm-plugin-mcp) == "$repo/state" ]] || {
    echo "Running container uses a different state directory"; exit 1;
}
# The original release predates job leases. Check the job database on bootstrap.
/usr/bin/python3 -I - <<'PY'
import sqlite3
with sqlite3.connect("file:state/jobs.sqlite3?mode=ro", uri=True) as db:
    if db.execute("SELECT count(*) FROM jobs WHERE state IN ('running','queued')").fetchone()[0]:
        raise SystemExit("Wait for managed jobs to finish before installing")
PY
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
cat > "$tmp/yumas-mcp-update.service" <<UNIT
[Unit]
Description=Apply a queued research MCP update
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$owner
WorkingDirectory=$repo
ExecStart=/usr/bin/python3 -I $repo/host_update.py
TimeoutStartSec=3h
UMask=0077
UNIT
cat > "$tmp/yumas-mcp-update.timer" <<'UNIT'
[Unit]
Description=Check the research MCP deployment queue

[Timer]
OnActiveSec=5s
OnUnitInactiveSec=30s
AccuracySec=2s

[Install]
WantedBy=timers.target
UNIT
systemd-analyze verify "$tmp"/yumas-mcp-update.{service,timer}
# Use the same guarded deployment path for the initial build.
bash apply-update.sh "$(git rev-parse HEAD)"
sudo install -m 0644 "$tmp"/yumas-mcp-update.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yumas-mcp-update.timer
sudo systemctl start yumas-mcp-update.service
systemctl is-active yumas-mcp-update.timer
docker compose ps
