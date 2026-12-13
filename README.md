# Yuma Research MCP — Docker deployment

General-purpose computational research backend for ChatGPT, including GPU and CPU workloads.

Assumes the existing connection uses OpenAI Secure MCP Tunnel. If not, adapt the tunnel process to the actual provider before starting. Do not expose the MCP port publicly.

1. Clone the repository: `git clone https://github.com/yumatezu/chatgpt-research-mcp.git; cd chatgpt-research-mcp`. Stop your own existing server and tunnel (Ctrl+C in their respective terminals), not other users' processes.
2. Verify `docker compose version` and `docker run --rm --gpus all ubuntu:22.04 nvidia-smi`. Use administrator-approved Docker access; Docker group access is effectively root.
3. In the cloned directory: `mkdir -p workspace state; chmod 700 workspace state; cp .env.example .env; chmod 600 .env; nano .env`. Fill UID/GID from `id -u` and `id -g`, a new token from `openssl rand -hex 32`, and existing tunnel ID/runtime API key. Set a released tunnel version if available. Do not share .env.
4. `cp smoke.py workspace/; docker compose up -d --build --remove-orphans; docker compose logs --tail=100 research`.
5. Refresh tool discovery in ChatGPT (edit/refresh plugin or reconnect as needed). Test get_gpu_status then execute_python(script="smoke.py"), get_job_results(job_id=...). Expected mean 3.0.

The container has NumPy, Pandas, SciPy, Matplotlib and statsmodels. PyTorch is not installed; install a driver-compatible wheel at image build time after checking nvidia-smi. The combined container has outbound networking for the tunnel; Python jobs also have network access. Do not execute untrusted scripts or expose the plugin to other users. GPU selection is advisory and does not enforce exclusive GPU allocation. CPU-only jobs hide CUDA devices from cooperative libraries, not hostile code. Jobs run one at a time, default 6-hour maximum, and survive chat disconnects but not container restarts; logs and metadata survive restarts. Use dedicated storage quotas if available. The MCP server and jobs share a container and UID; arbitrary Python can access its mounted workspace, job state and local token, so this is for a single trusted operator, not a multi-tenant sandbox. Do not mount host home, SSH keys, Docker socket or Codex credentials. The root supervisor launches MCP and the tunnel under distinct non-root UIDs, with separate environments; the control-plane key is not passed to MCP or jobs. This is weaker than separate containers: the network and resources are shared, and the tunnel's local admin listener may be reachable by jobs. Docker exec defaults to root; use the research UID/GID for routine shells. Docker administrators can access all secrets. The tunnel's upstream token is not an end-user authorization system: restrict the ChatGPT plugin/tunnel to your own account and do not share it. Verify that unauthenticated local requests return 401 before allowing execution. No full Docker or GPU test has been performed on your host.

Codex delegation is deliberately not enabled in this baseline; use your existing host CLI manually or create a separate authenticated agent worker, rather than exposing its credentials to arbitrary Python jobs.

## Single-container migration

Use the same Compose project directory/name as before and ensure jobs are finished before running `docker compose up -d --build --remove-orphans`. If the old deployment was in another directory/project, stop it using `docker compose down` from that old directory first. Keep workspace/state and .env. The only container is `yuma-research-mcp`. Both services restart together if either exits. Use `docker compose logs -f research` for combined logs. No new ports or tunnel ID required. This configuration has not been built or tested on the target server.
