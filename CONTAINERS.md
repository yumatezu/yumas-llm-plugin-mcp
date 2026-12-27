# Containers

One Compose project runs four containers from one image.

| Service | Container | Runs | Host port |
| --- | --- | --- | --- |
| `research` | `yumas-llm-plugin-mcp` | MCP tools, jobs, GPUs, monitoring | none |
| `chatgpt` | `yumas-mcp-chatgpt` | Gateway and the OpenAI tunnel client | none |
| `hermes` | `yumas-mcp-hermes` | Gateway, and the Unraid archive endpoint | 127.0.0.1:18765 |
| `claude` | `yumas-mcp-claude` | Gateway and cloudflared | 127.0.0.1:18767 |

Each gateway checks its own assistant's credential and forwards the request to
`research` with the internal `MCP_LOCAL_TOKEN` and the assistant's name. The
assistants therefore share one workspace, one job list and one set of limits,
and any of them can continue work that another started. `list_jobs` shows which
assistant submitted each job.

Jobs run only in `research`. Do not run a second copy of `server.py` against the
same state directory: it marks running jobs as interrupted at startup, and its
job and GPU limits exist only inside one process.

## Change one assistant

This leaves running jobs and the other assistants alone.

```sh
docker compose up -d claude       # after editing a CLAUDE_ value in .env
docker compose restart chatgpt
docker compose stop hermes        # also stops Unraid archive transfers
```

Changing `MCP_LOCAL_TOKEN`, `UNRAID_PULL_TOKEN`, a resource limit or the image
recreates `research`, which ends running jobs. A disabled assistant's container
stays up and idle. Ollama, Open WebUI and the Unraid receiver are independent.

## Access and resource tradeoffs

Deploy only on a trusted Linux host with rootful Docker, NVIDIA GPU
support and Docker Compose 2.24.4 or newer. Keep UID and GID 65532 reserved.
The collectors share the research container's network, CPU, memory and PID limits.

The root Docker sampler uses fixed GET requests. Anyone who gains root in the
research container could control the host through the Docker socket, even with a
read-only bind. The socket sits under a root-only directory. A separate GPU
sampler runs as 65532 with read-only host procfs and passwd mounts under a
restricted parent. The container retains its own PID namespace and uses the
host cgroup namespace for attribution. MCP jobs run as the configured research
user with no supplementary groups. They read snapshots. Do not grant them
root or change permissions on the private directories. Never expose the MCP
port to untrusted clients.

## Migrate from the single container

Do this once by hand. **Do not use `request_update` for this release.** The
older updater expects one service and will reject it after moving the checkout.

1. Wait for managed jobs to finish. Keep `.env`, `workspace` and `state`.
2. Set `MCP_LOCAL_TOKEN` in `.env` if it is empty. It is now always required.
3. If `compose.override.yaml` sets `ports` under `research`, move that block
   under `hermes`. Otherwise both services claim port 18765 and startup fails.
   Clients and the Unraid receiver keep their current address.
4. Update, build and start.

```sh
git switch main
git pull --ff-only origin main
docker compose config --services     # chatgpt claude hermes research, any order
docker tag yumas-llm-plugin-mcp:latest yumas-llm-plugin-mcp:before-split
docker compose build research        # the old container keeps running
docker compose stop research         # ends jobs and frees port 18765 for hermes
docker compose up -d --remove-orphans
docker compose ps
docker compose port hermes 18765
docker compose logs --tail=40
```

To go back, move `ports` back under `research` in `compose.override.yaml` if you
moved it, then run:

```sh
docker compose down                  # never add -v
git switch --detach f343cea
docker tag yumas-llm-plugin-mcp:before-split yumas-llm-plugin-mcp:latest
docker compose up -d --no-build
```

The systemd timer runs the updated `host_update.py` from the checkout, so later
releases can use `request_update` again.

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
