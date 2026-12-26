# One-container deployment

The optional Compose overlay runs the Docker and GPU samplers as child processes
of the existing supervisor. The only active Compose service is `research`
(container `yumas-llm-plugin-mcp`). The standard three-service layout stays
available. Ollama, Open WebUI and the receiver on Unraid are separate applications.

## Access and resource tradeoffs

Use this mode only on a trusted Linux host with rootful Docker, NVIDIA GPU
support and Docker Compose 2.24.4 or newer. Keep UID and GID 65532 reserved.
The original process isolation, network restrictions and per-collector memory
limits are reduced. The collectors now share the service network, CPU, memory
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

## Switch from the standard deployment

Wait for managed jobs to finish. Preserve your existing .env, workspace,
state, service logs and local port overrides. Run from the repository root.
Build first with the original Compose configuration active.

```sh
docker compose build research
```

Set this line in the repository .env on Linux. If you use compose.override.yaml
for Hermes LAN access, include it **between** the two paths, e.g.
`COMPOSE_FILE=compose.yaml:compose.override.yaml:compose.single.yaml`.
Preserve any other existing override files as well. Do not enable the
separate-collectors profile for normal operation.

```dotenv
COMPOSE_FILE=compose.yaml:compose.single.yaml
```

Check the active services. Proceed only if the result is exactly `research`.
Stop and remove the two old helper containers before starting the new writers.
These commands retain the named volumes. Keep the existing Compose project name.

```sh
docker compose config --services
docker compose --profile separate-collectors rm -sf docker-stats gpu-labels
docker compose up -d --no-build --force-recreate research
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
If a collector exits unexpectedly, existing research jobs continue. Restart
research after the jobs finish to restore the collector.

## Return to three containers

Stop research first so only one writer owns each snapshot. Restore your prior
COMPOSE_FILE setting (remove it if it was originally absent), then run
`docker compose up -d --build`. Do not delete volumes.
