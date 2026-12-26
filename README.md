# yumas-llm-plugin-mcp

Run CPU and GPU research jobs from ChatGPT and Nous Research Hermes Agent.
Both clients share one Streamable HTTP server, workspace, job queue and tool set.
Each credential grants full access, including Python execution. Use both clients
only for the same trusted operator. Keep port 18765 bound to loopback.

## Installation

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
Workspace and job state remain bind mounts.
Add the Hermes token if desired, then run `docker compose up -d --build`.
If already on the new code, stop the previous stack using
`docker compose -p OLD_PROJECT down` with the original project from
`docker compose ls`. Only one stack can bind the port at a time.

## Runtime and trust model

The container includes scientific Python, PyTorch 2.6.0 and torchvision 0.21.0 cu124, Ultralytics, OpenCV, ONNX Runtime GPU, Transformers, Accelerate, PyULog, PyArrow, openpyxl, scikit-learn and mlflow-skinny. This compatibility baseline targets driver 550.127.05; the image is not yet tested. Use trusted models and inputs only. The combined container has outbound networking for the tunnel; Python jobs also have network access. Do not execute untrusted scripts or expose the plugin to other users. GPU selection is advisory and does not enforce exclusive GPU allocation. CPU-only jobs hide CUDA devices from cooperative libraries, not hostile code. Jobs run one at a time by default, configurable with MAX_JOBS, default 6-hour maximum, and survive chat disconnects but not container restarts; logs and metadata survive restarts. Use dedicated storage quotas if available. The MCP server and jobs share a container and UID; arbitrary Python can access its mounted workspace, job state and local token, so this is for a single trusted operator, not a multi-tenant sandbox. Do not mount host home, SSH keys, Docker socket or Codex credentials. The root supervisor launches MCP and the tunnel under distinct non-root UIDs, with separate environments; the control-plane key is not passed to MCP or jobs. This is weaker than separate containers: the network and resources are shared, and the tunnel's local admin listener may be reachable by jobs. Docker exec defaults to root; use the research UID/GID for routine shells. Docker administrators can access all secrets. The tunnel's upstream token is not an end-user authorization system: restrict the ChatGPT plugin/tunnel to your own account and do not share it. Verify that unauthenticated local requests return 401 before allowing execution. No full Docker or GPU test has been performed on your host.

Codex delegation is deliberately not enabled in this baseline; use your existing host CLI manually or create a separate authenticated agent worker, rather than exposing its credentials to arbitrary Python jobs.

## Research upgrades

Optional .env settings: RESEARCH_CPUS=4, RESEARCH_MEMORY=16g, MAX_JOBS=1, MAX_JOB_SECONDS=21600. GPU conflicts are checked among managed jobs only; other researchers are not reserved or blocked. Limits are container-wide. Binary read uses base64 chunks up to 48 KiB; binary creation up to 1 MiB, no overwrite. edit_file requires the current SHA256 from file_info. For large datasets use SSH/SCP rather than MCP. MLflow library is installed, but no tracking server is deployed; use local tracking as appropriate. A persistent literature index and isolated Codex worker are not implemented.

After pulling the upgrade, build with docker compose up -d --build. Refresh MCP tool discovery. Copy smoke_gpu.py into workspace (only if it does not already exist) and submit_gpu_job with one or both authorized GPUs. Check get_job_results. ONNX CUDA provider execution requires a separate model-level test.

## Reviewed remote update requests

The MCP request_update(commit_sha) tool records an exact SHA in state/update-request.json and pauses new managed submissions. get_update_status and cancel_update_request are available. The request is untrusted, including when generated by a research script. It does not grant host access. Review the proposed GitHub commit independently before approval. From the host checkout, run bash apply-update.sh FULL_REVIEWED_SHA. The script verifies the SHA matches origin/main, rejects non-fast-forward updates and tracked local modifications, builds and replaces only the research service. No Docker socket, host keys or privileged host command execution is exposed to MCP. Do not run this script in a container, and do not set up an unattended watcher that trusts arbitrary request files. A request alone does not deploy anything. Initial upgrade requires manual git pull --ff-only and docker compose up -d --build. If a build fails the previous running container normally remains; the checkout may already have advanced. No automated rollback or unattended upgrade is implemented. After a successful deployment verify logs, plugin connectivity and tool discovery.
