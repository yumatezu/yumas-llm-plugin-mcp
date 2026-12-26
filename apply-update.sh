#!/usr/bin/env bash
# Run ONLY on the host, as the repository owner, after reviewing the exact commit.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
sha="${1:-}"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "Usage: bash apply-update.sh FULL_REVIEWED_SHA"; exit 2; }
exec 9>.git/research-update.lock
flock -n 9 || { echo "Another deployment is running"; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "Tracked working tree has changes; aborting"; exit 1; }
git fetch origin main
git merge-base --is-ancestor HEAD "$sha" || { echo "Update is not a fast-forward"; exit 1; }
[[ "$(git rev-parse origin/main)" == "$sha" ]] || { echo "Approved commit must match origin/main"; exit 1; }
if [[ -f state/update-request.json ]]; then
  # The request is untrusted data. Never execute or source its contents.
  python3 - "$sha" <<'PY'
import json, os, stat, sys
fd = os.open("state/update-request.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, "rb") as f:
    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
        raise SystemExit("Invalid request file")
    raw = f.read(4097)
    if len(raw) > 4096 or json.loads(raw).get("commit") != sys.argv[1]:
        raise SystemExit("Request does not match approved SHA")
PY
fi
printf 'Deploying reviewed commit %s; finish any research jobs first.\n' "$sha"
git merge --ff-only "$sha"
docker compose build docker-stats gpu-labels research
docker compose up -d --no-build research
rm -f -- state/update-request.json
docker compose ps research
echo "Deployment started. Verify logs and reconnect MCP before submitting new jobs."
