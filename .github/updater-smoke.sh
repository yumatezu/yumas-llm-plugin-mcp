#!/usr/bin/env bash
# This fixture owns the image tags and container name on a fresh GitHub runner.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
if docker inspect yumas-llm-plugin-mcp >/dev/null 2>&1 || docker image inspect yumas-llm-plugin-mcp:latest >/dev/null 2>&1; then
    echo "Unexpected pre-existing deployment"; exit 1
fi
tmp=$(mktemp -d)
origin=$tmp/origin
mkdir -p "$origin"
cp host_update.py update_queue.py "$origin/"
cd "$origin"
git init -q -b main
git config user.name CI
git config user.email ci@example.invalid
cat > compose.yaml <<'YML'
name: updater-smoke
services:
  research:
    build: .
    image: yumas-llm-plugin-mcp:latest
    container_name: yumas-llm-plugin-mcp
    volumes:
      - ./state:/state
  chatgpt: &assistant
    image: yumas-llm-plugin-mcp:latest
    pull_policy: never
  hermes: *assistant
  claude: *assistant
YML
cat > Dockerfile <<'DOCKER'
FROM python:3.12-slim
COPY fixture.py revision /
CMD ["python", "/fixture.py"]
DOCKER
cat > fixture.py <<'PY'
import http.server
import json
from pathlib import Path
import time

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.end_headers()

for file, data in [('/docker-stats/snapshot.json', {'sampled_at':time.time()}),
                   ('/gpu-labels/names.json',[time.time(),{}])]:
    p = Path(file)
    p.parent.mkdir()
    p.write_text(json.dumps(data))
http.server.HTTPServer(('127.0.0.1',18765),Handler).serve_forever()
PY
echo before > revision
git add .
git commit -qm initial
git clone -q "$origin" "$tmp/checkout"
echo after > revision
git commit -qam next
target=$(git rev-parse HEAD)
cd "$tmp/checkout"
mkdir state
trap 'docker compose down' EXIT
docker compose build research
docker compose up -d
test "$(docker compose exec -T research cat /revision)" = before
# Create the request and hold a running-job lease from inside the mounted container.
docker compose exec -T -u "$(id -u):$(id -g)" research python - "$target" <<'PY'
import json, sys, uuid
with open('/state/update-request.json','w') as f:
    json.dump(dict(id=uuid.uuid4().hex, version=1, commit=sys.argv[1]), f)
PY
docker compose exec -T -d research python -c '
import fcntl, os, time
fd = os.open("/state", os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_SH)
open("/state/running","w").close()
while not os.path.exists("/state/finish"):
    time.sleep(.1)
os.close(fd)
open("/state/finished","w").close()'
for _ in {1..40}; do [[ -f state/running ]] && break; sleep .25; done
test -f state/running
python3 -I host_update.py
test -f state/update-request.json
touch state/finish
for _ in {1..40}; do [[ -f state/finished ]] && break; sleep .25; done
test -f state/finished
python3 -I host_update.py
test "$(git rev-parse HEAD)" = "$target"
for service in research chatgpt hermes claude; do
    test "$(docker compose exec -T "$service" cat /revision)" = after
done
python3 -c 'import json; assert json.load(open("state/update-result.json"))["state"]=="deployed"'
