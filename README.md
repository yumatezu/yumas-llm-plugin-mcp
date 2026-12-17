# Yuma Research MCP — Docker deployment

General-purpose computational research backend for ChatGPT, including GPU and CPU workloads.

Assumes the existing connection uses OpenAI Secure MCP Tunnel. If not, adapt the tunnel process to the actual provider before starting. Do not expose the MCP port publicly.

1. Clone the repository: `git clone https://github.com/yumatezu/chatgpt-research-mcp.git; cd chatgpt-research-mcp`. Stop your own existing server and tunnel (Ctrl+C in their respective terminals), not other users' processes.
2. Verify `docker compose version` and `docker run --rm --gpus all ubuntu:22.04 nvidia-smi`. Use administrator-approved Docker access; Docker group access is effectively root.
3. In the cloned directory: `mkdir -p workspace state; chmod 700 workspace state; cp .env.example .env; chmod 600 .env; nano .env`. Fill UID/GID from `id -u` and `id -g`, a new token from `openssl rand -hex 32`, and existing tunnel ID/runtime API key. Set a released tunnel version if available. Do not share .env.
4. `cp smoke.py workspace/; docker compose up -d --build --remove-orphans; docker compose logs --tail=100 research`.
5. Refresh tool discovery in ChatGPT (edit/refresh plugin or reconnect as needed). Test get_gpu_status then execute_python(script="smoke.py"), get_job_results(job_id=...). Expected mean 3.0.

The container includes scientific Python, PyTorch 2.6.0 and torchvision 0.21.0 cu124, Ultralytics, OpenCV, ONNX Runtime GPU, Transformers, Accelerate, PyULog, PyArrow, openpyxl, scikit-learn and mlflow-skinny. This compatibility baseline targets driver 550.127.05; the image is not yet tested. Use trusted models and inputs only. The combined container has outbound networking for the tunnel; Python jobs also have network access. Do not execute untrusted scripts or expose the plugin to other users. GPU selection is advisory and does not enforce exclusive GPU allocation. CPU-only jobs hide CUDA devices from cooperative libraries, not hostile code. Jobs run one at a time by default, configurable with MAX_JOBS, default 6-hour maximum, and survive chat disconnects but not container restarts; logs and metadata survive restarts. Use dedicated storage quotas if available. The MCP server and jobs share a container and UID; arbitrary Python can access its mounted workspace, job state and local token, so this is for a single trusted operator, not a multi-tenant sandbox. Do not mount host home, SSH keys, Docker socket or Codex credentials. The root supervisor launches MCP and the tunnel under distinct non-root UIDs, with separate environments; the control-plane key is not passed to MCP or jobs. This is weaker than separate containers: the network and resources are shared, and the tunnel's local admin listener may be reachable by jobs. Docker exec defaults to root; use the research UID/GID for routine shells. Docker administrators can access all secrets. The tunnel's upstream token is not an end-user authorization system: restrict the ChatGPT plugin/tunnel to your own account and do not share it. Verify that unauthenticated local requests return 401 before allowing execution. No full Docker or GPU test has been performed on your host.

Codex delegation is deliberately not enabled in this baseline; use your existing host CLI manually or create a separate authenticated agent worker, rather than exposing its credentials to arbitrary Python jobs.

## Single-container migration

Use the same Compose project directory/name as before and ensure jobs are finished before running `docker compose up -d --build --remove-orphans`. If the old deployment was in another directory/project, stop it using `docker compose down` from that old directory first. Keep workspace/state and .env. The only container is `yuma-research-mcp`. Both services restart together if either exits. Use `docker compose logs -f research` for combined logs. No new ports or tunnel ID required. This configuration has not been built or tested on the target server.

## Research upgrades

Optional .env settings: RESEARCH_CPUS=4, RESEARCH_MEMORY=16g, MAX_JOBS=1, MAX_JOB_SECONDS=21600. GPU conflicts are checked among managed jobs only; other researchers are not reserved or blocked. Limits are container-wide. Binary read uses base64 chunks up to 48 KiB; binary creation up to 1 MiB, no overwrite. edit_file requires the current SHA256 from file_info. For large datasets use SSH/SCP rather than MCP. MLflow library is installed, but no tracking server is deployed; use local tracking as appropriate. A persistent literature index and isolated Codex worker are not implemented.

After pulling the upgrade, build with docker compose up -d --build. Refresh MCP tool discovery. Copy smoke_gpu.py into workspace (only if it does not already exist) and submit_gpu_job with one or both authorized GPUs. Check get_job_results. ONNX CUDA provider execution requires a separate model-level test.

## Reviewed remote update requests

The MCP request_update(commit_sha) tool records an exact SHA in state/update-request.json and pauses new managed submissions. get_update_status and cancel_update_request are available. The request is untrusted, including when generated by a research script. It does not grant host access. Review the proposed GitHub commit independently before approval. From the host checkout, run bash apply-update.sh FULL_REVIEWED_SHA. The script verifies the SHA matches origin/main, rejects non-fast-forward updates and tracked local modifications, builds and replaces only the research service. No Docker socket, host keys or privileged host command execution is exposed to MCP. Do not run this script in a container, and do not set up an unattended watcher that trusts arbitrary request files. A request alone does not deploy anything. Initial upgrade requires manual git pull --ff-only and docker compose up -d --build. If a build fails the previous running container normally remains; the checkout may already have advanced. No automated rollback or unattended upgrade is implemented. After a successful deployment verify logs, plugin connectivity and tool discovery.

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
rotations (roughly 9 MiB total). The known MCP token, tunnel API key, and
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

## Headless engineering runtime

The image contains a second Python environment at `/opt/engineering`.
It is built independently of the existing CUDA/PyTorch environment, within
the same research container. It uses Python 3.10, CadQuery 2.5.2, OpenVSP
3.41.0 (the community `timryanb/label/no_graphics` Linux x86-64 conda build),
and pyBEMT 0.1.0 from the upstream commit
`c5c7b6bb990f26e7fddafb8dca1199f1b5649bde`. NumPy and SciPy are pinned to compatible 1.x versions.
This is a CPU-only engineering environment; the existing research runtime
and GPU submission behavior remain unchanged.

The Docker build runs `engineering_smoke.py` in the final image. It
checks a known CAD solid volume, writes STEP and STL files, generates
an OpenVSP POD geometry file and checks pyBEMT airfoil interpolation
and solver import. These are installation smoke tests, not validated
fluid, structural or acoustic simulations. The build fails if a check
fails. The image also records the results in
`/opt/research/engineering-manifest.json`. No additional service, privileged
mode, Docker socket or host mounts are introduced.

### MCP usage

- `get_engineering_status()` reports the engineering runtime availability,
  installed package versions and build-time smoke results.
- `submit_simulation(case="demo", runtime="engineering", timeout_seconds=300)`
  selects the CPU-only engineering interpreter.
- The default `runtime="research"` preserves the existing Python/CUDA setup.
  A GPU selection with `runtime="engineering"` is rejected.
- The selected runtime and interpreter path are recorded in each run's
  `runtime.json`, alongside the captured inputs.

To exercise the installed tools using MCP, create
`simulations/engineering-smoke/config.json` containing `{}` and
`simulations/engineering-smoke/simulate.py` containing:

```python
import subprocess, sys

subprocess.run([
    sys.executable, "/opt/research/engineering_smoke.py",
    "--output-dir", "output"
], check=True)
```

Then validate the case and submit it with the engineering runtime.
Retrieve its status, log and STEP/STL/VSP3 outputs as for any simulation.
This build stage downloads packages from Docker Hub, conda-forge,
the OpenVSP community channel and GitHub; the server host must have
network access and adequate disk space during the build. Top-level
versions are pinned; transitive conda dependencies are resolved at build
time. OpenFOAM and acoustic solvers are not included yet.
