# Host-managed MCP updates

The Ubuntu host checks a single deployment queue every 30 seconds. It runs
a transient Python process under the checkout owner via a systemd timer.
It replaces all four containers together. To change one assistant without
stopping jobs, see [Containers](CONTAINERS.md).
Pushing to GitHub alone does not trigger a deployment.

## Install once on an existing deployment

Use the regular Ubuntu account that owns the checkout, has Docker access
and can write the bind-mounted state directory. Use a local Linux filesystem
supporting flock. The account needs noninteractive Git access to origin from
systemd, including a persistent deploy key or credential helper for private
repositories. An SSH agent available only in the interactive shell may fail.
Keep the existing project name, image tag, container name and state bind.
Move local port customizations to compose.override.yaml and keep secrets in
.env. Check the Ollama origin there before installing.

The previous release has no deployment lock. Wait for managed jobs to finish
and avoid starting new work during this first installation. From the checkout:

```sh
git switch main
git pull --ff-only origin main
bash install-updater.sh
```

The installer checks the checkout, state path, job database and systemd units.
It rebuilds the MCP container and uses sudo to install and start the timer.
The service itself runs as the calling account. Verify the resulting
`updater_recent` flag through `get_update_status()`. If installing on a new
machine, first start the normal deployment as described in README.md.

## Request an update

1. Check the exact full commit on the repository's main branch and its CI
   results. Ask ChatGPT to call `request_update(commit_sha)` for that SHA.
2. New managed jobs pause. Current jobs hold shared locks until completion.
   The host requires the exclusive lock before building. A duplicate pending
   SHA returns the same request. A different SHA requires cancellation first.
3. The host checks that tracked files are clean and the requested commit is
   the current fetched origin/main tip, reachable by fast-forward. It builds
   while the current container runs. It then replaces
   the project's containers.
4. Expect a short MCP disconnect. Reconnect, refresh tool discovery if needed
   and check `get_update_status().last_update`. Verify the commit and look for
   `deployed`. A missing pending request alone does not establish success.

The health check expects HTTP 401 for unauthenticated MCP access and fresh
Docker and GPU snapshots, a gateway that reaches research, and all four
containers running. It does not exercise remote client connectivity.
A failed build leaves the running container alone. If the replacement fails
readiness, the worker tries the previous image under the current Compose
configuration. The Git checkout stays at the requested commit. Inspect
`rolled_back`, `failed` or `interrupted` before retrying. There is no
automatic rollback of the checkout, configuration or data.

## Trust and recovery

Enabling the timer delegates deployment of the trusted main tip to clients
that can write the queue, including every authenticated MCP client and trusted
research code with state access. Protect the checkout, Git remote and main
branch. The host rejects arbitrary refs and shell commands. The worker does
not query GitHub Actions itself. Check CI before requesting a deployment.
If the timer is stopped, cancel pending requests to resume job submission.
A running deployment holds the exclusive lock and cannot be cancelled via MCP.
A heartbeat older than two minutes can be normal during a long build.

```sh
systemctl status yumas-mcp-update.timer
sudo journalctl -u yumas-mcp-update.service -n 80 --no-pager
sudo systemctl disable --now yumas-mcp-update.timer
```

The final command disables future ticks. To re-enable them, use
`sudo systemctl enable --now yumas-mcp-update.timer`. For an explicit manual
deployment, run `bash apply-update.sh FULL_SHA` as the checkout owner.
