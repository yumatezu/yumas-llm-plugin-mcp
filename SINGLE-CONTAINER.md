# Upgrade the MCP server on main

The research host runs one Compose service, `research`, in the container
`yumas-llm-plugin-mcp`. GPU labels and Docker stats run under its supervisor.
Ollama, Open WebUI and the optional receiver on Unraid remain independent.

## Access and resource tradeoffs

Deploy only on a trusted Linux host with rootful Docker, NVIDIA GPU
support and Docker Compose 2.24.4 or newer. Keep UID and GID 65532 reserved.
The collectors share the service network, CPU, memory
and PID limits. Most of the benefit is a simpler container list.

The root Docker sampler uses fixed GET requests. Anyone who gains root in this
container could control the host through the Docker socket, even with a
read-only bind. The socket sits under a root-only directory. A separate GPU
sampler runs as 65532 with read-only host procfs and passwd mounts under a
restricted parent. The container retains its own PID namespace and uses the
host cgroup namespace for attribution. MCP jobs run as the configured research
user with no supplementary groups. They read snapshots. Do not grant them
root or change permissions on the private directories. Never expose the MCP
port to untrusted clients.

## Migrate an existing checkout

Wait for managed jobs to finish. Preserve .env, workspace, state, service logs
and any local port binding. If you edited compose.yaml directly, move your
port setting to compose.override.yaml using compose.override.example.yaml
before updating. Review any other changes before switching branches.

Remove the old compose.single.yaml entry from COMPOSE_FILE in .env or your
shell. If you only used the standard files plus that overlay, remove the
COMPOSE_FILE line entirely. Compose loads compose.override.yaml automatically.

```sh
git fetch origin
git switch main
git pull --ff-only origin main
docker compose config --services
docker compose build research
```

Expect only `research`. The following command removes obsolete containers
in this Compose project. Check that the only obsolete services are gpu-labels
and docker-stats. Keep the same project name and retain volumes.

```sh
docker compose up -d --no-build --remove-orphans research
docker compose ps
docker compose port research 18765
docker compose logs --tail=40 research
```

Confirm the port binding still matches your client configuration. After ten
seconds, check both samples from the research user's perspective.

```sh
docker compose exec -T research sh -c 'exec python - "$RESEARCH_UID" "$RESEARCH_GID"' <<'PY'
import json, os, sys, time
os.setgroups([])
os.setgid(int(sys.argv[2]))
os.setuid(int(sys.argv[1]))
for path in ("/opt/docker-private/docker.sock", "/opt/gpu-private/proc/1"):
    try:
        os.stat(path)
    except PermissionError:
        continue
    raise SystemExit("Unexpected access to " + path)
with open("/docker-stats/snapshot.json") as f:
    data = json.load(f)
with open("/gpu-labels/names.json") as f:
    stamp, tasks = json.load(f)
if not (0 <= time.time()-data["sampled_at"] < 30 and 0 <= time.time()-stamp < 8):
    raise SystemExit("Stale monitoring data")
print(len(data["containers"]), "containers,", len(tasks), "GPU allocations")
PY
```

Refresh MCP discovery and check get_docker_stats and get_gpu_processes.
Use get_service_logs with docker-stats or gpu-labels for collector diagnostics.
If a collector exits unexpectedly, the supervisor relaunches that collector
with delays from 1 to 60 seconds. Existing research jobs continue.
