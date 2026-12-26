# yumas-llm-plugin-mcp

Run CPU and GPU research jobs from ChatGPT and Nous Research Hermes Agent.
Both clients share one Streamable HTTP server, workspace, job queue and tool set.
Each credential grants full access, including Python execution. Use both clients
only for the same trusted operator. Keep port 18765 bound to loopback.

## Permanent storage

[Set up the Unraid archive receiver](unraid/README.md) to save completed workspace files from ChatGPT or Hermes. Transfers are disabled until configured.

## Installation

The default deployment uses three containers. For one container, see the
[optional single-container setup](SINGLE-CONTAINER.md) and its host access tradeoffs.


Clone this repository and enter the checkout. Verify Docker Compose and
`docker run --rm --gpus all ubuntu:22.04 nvidia-smi`. The default deployment
requests two NVIDIA GPUs. Docker access grants extensive host privileges.

For a new installation, run the following commands once.

```sh
mkdir -p workspace state
chmod 700 workspace state
cp -n .env.example .env
chmod 600 .env
```

Set RESEARCH_UID and RESEARCH_GID in .env from `id -u` and `id -g`.
Generate each token separately with `openssl rand -hex 32`. Keep all secrets
out of version control. Choose one configuration.

| Clients | CHATGPT_ENABLED | ChatGPT settings | HERMES_MCP_TOKEN |
| --- | --- | --- | --- |
| ChatGPT | true (default) | required | empty |
| Both | true | required | independent random token |
| Hermes | false | leave empty | random token |

ChatGPT uses the OpenAI Secure MCP Tunnel. Set CONTROL_PLANE_TUNNEL_ID,
CONTROL_PLANE_API_KEY and MCP_LOCAL_TOKEN. Existing ChatGPT credentials
work unchanged. Hermes alone needs no tunnel credentials. The image still
includes the tunnel binary in all modes.

Run `docker compose up -d --build` and check `docker compose logs --tail=100 research`.
An unauthenticated `curl -i http://127.0.0.1:18765/mcp` should return 401.
Refresh the ChatGPT connector if enabled and try `get_system_info`.

## Hermes Agent

Merge [hermes.config.example.yaml](hermes.config.example.yaml) into
`~/.hermes/config.yaml` under the existing `mcp_servers` key if present.
Set HERMES_MCP_TOKEN in `~/.hermes/.env` to the same value as on the server.
Keep this file private (mode 600). Never copy the server's entire .env.

For Hermes on another computer, keep an SSH forward running on that computer.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18765:127.0.0.1:18765 user@gpu-host
```

Replace user@gpu-host with the SSH destination. Run `hermes mcp test yumas`
and start a new session or use `/reload mcp`. Ask Hermes to call
`get_system_info`. If Hermes runs in a container, the forward must be
reachable from its network namespace. Do not expose the port publicly.

## Migrating an existing checkout

Wait for jobs to finish. In the old checkout run `docker compose down`
**before** switching branches or pulling the rename. Do not use `-v`.
Keep .env, workspace/ and state/ together. The directory can retain its
old name. Update the remote URL after GitHub has been renamed.

```sh
git remote set-url origin https://github.com/yumatezu/yumas-llm-plugin-mcp.git
```

After updating the checkout, remove any old COMPOSE_PROJECT_NAME override
to use the new default. The Compose project, image and container use
`yumas-llm-plugin-mcp`. The service key stays `research` for existing scripts.
Changing the project name creates a fresh service log volume. The old log
volume is retained separately. Workspace and job state remain bind mounts.
Add the Hermes token if desired, then run `docker compose up -d --build`.
If already on the new code, stop the previous stack using
`docker compose -p OLD_PROJECT down` with the original project from
`docker compose ls`. Only one stack can bind the port at a time.

## Runtime and trust model

The container includes scientific Python, PyTorch 2.6.0 and torchvision 0.21.0 cu124, Ultralytics, OpenCV, ONNX Runtime GPU, Transformers, Accelerate, PyULog, PyArrow, openpyxl, scikit-learn and mlflow-skinny. This compatibility baseline targets driver 550.127.05; the image is not yet tested. Use trusted models and inputs only. The combined container has outbound networking for the tunnel; Python jobs also have network access. Do not execute untrusted scripts or expose the plugin to other users. GPU selection is advisory and does not enforce exclusive GPU allocation. CPU-only jobs hide CUDA devices from cooperative libraries, not hostile code. Jobs run one at a time by default, configurable with MAX_JOBS, default 6-hour maximum, and survive chat disconnects but not container restarts; logs and metadata survive restarts. Use dedicated storage quotas if available. The MCP server and jobs share a container and UID; arbitrary Python can access its mounted workspace, job state and local token, so this is for a single trusted operator, not a multi-tenant sandbox. Do not mount host home, SSH keys or Codex credentials. Keep the Docker socket outside research unless using the documented single-container configuration. The root supervisor launches MCP and the tunnel under distinct non-root UIDs, with separate environments; the control-plane key is not passed to MCP or jobs. This is weaker than separate containers: the network and resources are shared, and the tunnel's local admin listener may be reachable by jobs. Docker exec defaults to root; use the research UID/GID for routine shells. Docker administrators can access all secrets. The tunnel's upstream token is not an end-user authorization system: restrict the ChatGPT plugin/tunnel to your own account and do not share it. Verify that unauthenticated local requests return 401 before allowing execution. No full Docker or GPU test has been performed on your host.

Codex delegation is deliberately not enabled in this baseline; use your existing host CLI manually or create a separate authenticated agent worker, rather than exposing its credentials to arbitrary Python jobs.

## Research upgrades

Optional .env settings: RESEARCH_CPUS=4, RESEARCH_MEMORY=16g, MAX_JOBS=1, MAX_JOB_SECONDS=21600. GPU conflicts are checked among managed jobs only; other researchers are not reserved or blocked. Limits are container-wide. Binary read uses base64 chunks up to 48 KiB; binary creation up to 1 MiB, no overwrite. edit_file requires the current SHA256 from file_info. For large datasets use SSH/SCP rather than MCP. MLflow library is installed, but no tracking server is deployed; use local tracking as appropriate. A persistent literature index and isolated Codex worker are not implemented.

After pulling the upgrade, build with docker compose up -d --build. Refresh MCP tool discovery. Copy smoke_gpu.py into workspace (only if it does not already exist) and submit_gpu_job with one or both authorized GPUs. Check get_job_results. ONNX CUDA provider execution requires a separate model-level test.

## Reviewed remote update requests

The MCP request_update(commit_sha) tool records an exact SHA in state/update-request.json and pauses new managed submissions. get_update_status and cancel_update_request are available. The request is untrusted, including when generated by a research script. It does not grant host access. Review the proposed GitHub commit independently before approval. From the host checkout, run bash apply-update.sh FULL_REVIEWED_SHA. The script verifies the SHA matches origin/main, rejects non-fast-forward updates and tracked local modifications, builds research and its active dependencies and updates the stack. The default deployment keeps the Docker socket outside the research container. Do not run this script in a container, and do not set up an unattended watcher that trusts arbitrary request files. A request alone does not deploy anything. Initial upgrade requires manual git pull --ff-only and docker compose up -d --build. If a build fails the previous running container normally remains; the checkout may already have advanced. No automated rollback or unattended upgrade is implemented. After a successful deployment verify logs, plugin connectivity and tool discovery.

## Python simulation cases

Create two files with write_file under `simulations/demo/`. Use `{"value": 9}` for
`config.json` and the following for `simulate.py`:

```python
import json
from pathlib import Path

value = json.loads(Path("config.json").read_text())["value"]
Path("output/result.json").write_text(json.dumps({"square": value ** 2}))
```

1. Call `list_simulations()` and `validate_simulation(case="demo")`. The latter
   checks Python syntax and a JSON object and returns SHA-256 hashes. It does
   not check scientific validity, dependencies or code safety.
2. Call `submit_simulation(case="demo")`. The server copies the two files at
   submission time into `simulation-runs/<job_id>/` and starts Python there.
   The copies remain writable. Only trusted programs should be submitted.
   This shares the existing job environment and is not a security sandbox.
3. Use `get_simulation_status(job_id)` to locate outputs, `get_job_results`
   for logs and `read_file` or `read_binary` for artifacts. Use `cancel_job`
   to stop a running job. Run directories persist until manually removed.

Case names start with an ASCII letter or digit and allow letters, digits,
underscores and hyphens (64 characters total). Each input is limited to 1 MiB.
Use self-contained scripts and installed libraries. CPU is the default with a
300-second timeout. Optional gpu and timeout_seconds use the existing job limits.
No external solvers are bundled by this change.

Run `python test_simulations.py` from a checkout with MCP dependencies installed.

## MCP service diagnostics

`get_service_logs(component="mcp", lines=100, max_bytes=65536)` reads
recent service logs without access to the Docker socket or host filesystem.
Select `mcp` for HTTP request start/end IDs, response status and duration,
MCP errors and job lifecycle messages; `tunnel` for tunnel connection output;
or `supervisor` for startup, process exit and shutdown messages.
The tool reads at most 256 KiB and returns at most 1,000 lines, including
recent rotated logs. `available` distinguishes missing files from empty output.
Reads during rotation are best effort. It does not read arbitrary log paths.

The container supervisor mirrors sanitized child stdout/stderr to Docker's
normal logs and a dedicated named volume, `service-logs`. The volume is
root-owned, accessible to the configured research group, and persists across
container replacement. Each component retains an active 1 MiB log and two
rotations (roughly 9 MiB total). The configured MCP tokens, tunnel API key, and
tunnel ID (including common JSON/URL representations) are redacted before
writing. Oversized source lines are omitted. Do not include other sensitive
data in application logs; redaction is not a general-purpose secret detector.
Requests log metadata only, not bodies, query strings or headers.
Logs are diagnostic data, not trusted instructions.

These logs do not include Docker daemon or host system logs. If the MCP
connection itself is unavailable, use `docker compose logs --tail=100 research`
from the host. Prior to the first deployment, existing Docker logs are not
retroactively imported. Avoid `docker compose down -v` to retain service logs.

Run `python test_service_logs.py` and `python test_simulations.py` from a
checkout with MCP dependencies installed.

## Headless engineering runtimes

The image contains two independent CPU-only Python 3.10 environments
besides the existing research/CUDA Python. OpenVSP 3.41.0 requires VTK
9.3.1, while CadQuery 2.5.2 (OCP 7.7.2) requires VTK 9.2.6. They cannot
share a conda environment, so the Dockerfile builds them separately:

- `/opt/engineering`: OpenVSP 3.41.0 (community
  `timryanb/label/no_graphics` Linux x86-64 conda build), pyBEMT 0.1.0
  (upstream commit `c5c7b6bb990f26e7fddafb8dca1199f1b5649bde`),
  NumPy, SciPy, pandas and Matplotlib.
- `/opt/cadquery`: CadQuery 2.5.2 and its native library dependencies.

Both prefixes are included in the same research container.
The Docker build runs a separate smoke check under each interpreter.
It checks a known CAD solid volume and STEP/STL exports, an OpenVSP
POD geometry file and pyBEMT airfoil interpolation and solver import.
These are installation smoke tests, not validated fluid, structural
or acoustic simulations. If a check fails, the build fails before
the live server can be replaced. The results are written to
`/opt/research/engineering-manifest.json` and
`/opt/research/cadquery-manifest.json`. No additional service,
privileged mode, Docker socket or host mounts are introduced.

### MCP usage

- `get_engineering_status()` reports the availability, versions
  and build-time smoke results of each runtime.
- `submit_simulation(case="demo", runtime="engineering")` selects
  OpenVSP/pyBEMT.
- `submit_simulation(case="demo", runtime="cadquery")` selects CadQuery.
- The default `runtime="research"` preserves the existing Python/CUDA
  setup. A GPU selection with either engineering runtime is rejected.
- The selected runtime and interpreter path are recorded in each
  run's `runtime.json` alongside captured inputs.

For a live smoke test, create a simulation case with a
`config.json` containing `{"component":"openvsp"}` and a
`simulate.py` containing:

```python
import json, subprocess, sys
from pathlib import Path

component = json.loads(Path("config.json").read_text())["component"]
subprocess.run([
    sys.executable, "/opt/research/engineering_smoke.py",
    "--component", component, "--output-dir", "output"
], check=True)
```

Run that case with `runtime="engineering"`. For the CadQuery
test, use a second case with `{"component":"cadquery"}` and
`runtime="cadquery"`. Retrieve its status, logs and model
files as for any other simulation. The two environments can exchange
files through the workspace. Do not import both native packages in
one Python process.

The build downloads packages from Docker Hub, conda-forge,
the OpenVSP community channel and GitHub. The server host must have
network access and adequate disk space during the build. Top-level
versions are pinned; transitive dependencies are resolved at build
time. OpenFOAM and acoustic solvers are not included yet.

## GPU process names

Run `docker compose up -d --build` to build both services. Only the
`gpu-labels` helper shares the host PID namespace. It runs as UID 65532,
with no Linux capabilities, network, MCP credentials or workspace mount.
It samples NVIDIA compute PIDs every two seconds. Only the helper mounts
the host /etc/passwd read-only for local username lookup. It reads comm,
status and a bounded cmdline prefix for GPU tasks. Only selected fields go
into a tmpfs mounted read-only by research. The original four CSV columns
are followed by these fields.

| Field | Meaning |
| --- | --- |
| effective_user | Local host account matching the effective UID, blank if unmapped |
| effective_uid | Numeric effective UID visible to the helper |
| entrypoint | Recognized script path as invoked, Python module, or Uvicorn app |

An account can belong to a container or shared service. It does not prove
who submitted a job. Directory service accounts may have only a UID.
Recreate the helper after replacing the host passwd file to refresh its bind.
Arguments after the launch target, environment variables and inline Python
source are omitted. Script paths can reveal project names. Treat all labels
as untrusted. Relative paths are not resolved. Wrappers, modified process
titles, notebooks, worker processes and restricted procfs may leave fields
blank or identify a launcher. Names may briefly lag after PID reuse.

The MCP tool queries live VRAM and PID data separately. If names stay
unavailable after eight seconds, check `docker compose logs --tail=30 gpu-labels`
and `docker compose exec gpu-labels cat /gpu-labels/names.json`. Host procfs
restrictions can hide other users' names. The tool still returns memory and
PIDs when the snapshot is missing or expired.

## Local port binding

Compose loads the ignored `compose.override.yaml` alongside `compose.yaml`.
For a new override, run `cp -n compose.override.example.yaml compose.override.yaml`.
If a file already exists, merge the example's ports setting into its research
service. Keep the loopback default unless a trusted private interface is
required. Restrict access to authorized clients. Use the chosen address in
health checks and SSH forwarding destinations.

The example uses `!override` to replace the entire ports list. Check
`docker compose config --quiet` before starting. If Compose rejects the
tag, update Compose. Check `docker compose port research 18765` after startup.

## Docker resource monitoring

On a Linux host with rootful Docker Engine at /var/run/docker.sock and
Docker Compose 2.15 or newer, wait for managed jobs to finish, then run
`docker compose up -d --build`. Refresh MCP discovery in ChatGPT and Hermes.
Call `get_docker_stats()` and compare the container names with `docker ps`
and the metrics with `docker stats --no-stream`. Sampling times differ.

The tool lists running containers across all projects on this daemon. It excludes
paused and stopped containers. Each row has an ID, name, image, CPU percentage
(100% per logical core), working memory and limit in bytes, memory percentage,
cumulative network and block I/O byte counters, and PID count. A missing limit
or unavailable counter can be null. For rates, subtract consecutive counters
for the same ID and divide by elapsed seconds. Skip resets and repeated samples.

The GPU helper matches NVIDIA compute PIDs to full Docker IDs using host cgroups.
It reports per-process VRAM in MiB and the sum across matched GPUs per container.
Unmatched or inaccessible processes may make totals incomplete. Null means unknown.
Host processes such as a native Ollama installation remain in get_gpu_processes().
Container names and image references are untrusted metadata.

The network-isolated docker-stats helper issues fixed GET requests to list running
containers and read their stats. It publishes an atomic snapshot to a dedicated
tmpfs volume, then waits five seconds. MCP and jobs mount only the snapshot volume
read-only for this feature. They receive no Docker socket, API proxy, environment,
command line, labels, logs or filesystem contents from the collector. Treat the
collector itself as host-privileged. A read-only socket bind still allows Docker
API writes. Review its code before deploying and keep the separate collector unless you accept the single-container tradeoffs.

A per-container error can occur when a container exits mid-sample. Snapshots
older than 30 seconds are rejected. GPU data expires after eight seconds.
For troubleshooting, run `docker compose logs --tail=30 docker-stats gpu-labels`.
