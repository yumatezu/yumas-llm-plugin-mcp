# Archive research results on Unraid

ChatGPT or Hermes calls `archive_to_unraid(filename="results/run.csv", chat_title="Hermes Setup Title")`.
The tool takes a snapshot of a completed regular file relative to the workspace.
The Unraid receiver polls every 30 seconds, downloads it, verifies the saved
bytes against the snapshot SHA-256 and publishes `Hermes-Setup-Title/run.csv` before sending
an acknowledgement. Poll `get_archive_status(archive_id="<id>")` from either
client. Wait for `archived` and verify on the NAS before removing originals.
Only the staging copy on the research host is removed on acknowledgement.

## Chat folders

Pass the current conversation title as `chat_title` on every call. If the
client cannot see the title, provide a label once in the conversation and
ask it to reuse that label. The archive service has no access to chat history.
Treat the title as data visible to the shared research host.

Spaces and punctuation become hyphens. The server keeps Unicode letters
and numbers and limits the folder name to 160 UTF-8 bytes. Titles that
normalize to the same name share a folder. Changing the label affects future
uploads only. The queue reserves filenames in order, so later copies become
`run-2.csv`, `run-3.csv`, etc. Keep the queue database to retain those
reservations. A conflicting file created manually blocks delivery if its
contents differ. Read the returned `folder` and `filename` for the exact path.

### Upgrading from UUID folders

1. Stop the receiver between transfers, replace its mounted `pull.py` with
   the version in this directory, then restart it. Recreate the container
   for a single-file bind mount. Keep the existing token and UID/GID.
2. Update and rebuild the research service as below. Refresh the MCP tools
   in ChatGPT and Hermes. The new server holds titled transfers until a
   compatible receiver polls. Old queued entries keep their UUID folders.
3. Verify a small transfer. Existing data stays in place. Historical records
   have no chat title, so they cannot be reliably grouped automatically.

Replace `RESEARCH_HOST_IP` below with the research server's LAN address. Keep the
real address in the private files only: `compose.override.yaml` on the research
host, and `.env` or the Docker template on Unraid. Git ignores the first two.

## Research host

Use the `main` branch. Keep the existing port binding reachable
from Unraid. The repository defaults to loopback, so retain your local
mapping in `compose.override.yaml` for direct LAN access. It belongs under the
`hermes` service, which forwards archive requests to research:

```yaml
services:
  hermes:
    ports: !override
      - "RESEARCH_HOST_IP:18765:18765"
```

Check `git diff`
before updating and preserve local changes. Generate a separate random token
with `openssl rand -hex 32`. Add `UNRAID_PULL_TOKEN=<generated value>` to the
existing private .env on the research host. Keep the ChatGPT and Hermes tokens
unchanged. An empty pull token disables transfers.

After active jobs finish, run from the checkout.

```sh
git switch main && git pull --ff-only origin main
git diff --check && docker compose config --quiet
docker compose build research && docker compose up -d
docker compose ps
```

Refresh the tool list in each client. The worker API uses the existing
port, with a distinct bearer token restricted to pending transfers, downloads
and acknowledgements. No NAS password or NAS mount belongs on this host.

## Unraid

### Unraid Docker tab

Use one installation method per destination. If you already run the receiver,
edit its existing template instead of creating a duplicate.

1. Create a dedicated writable archive directory owned by 1000:100, or adjust
   the user in Extra Parameters. Place [pull.py](pull.py) in
   `/mnt/user/appdata/yumas-archive/` and make it readable by the container.
2. Copy [my-yumas-archive.xml](my-yumas-archive.xml) to
   `/boot/config/plugins/dockerMan/templates-user/` without overwriting any
   existing template. In Docker → Add Container select yumas-archive.
3. Review both paths, enter the research server address and the dedicated pull
   token, and apply. Enable
   Autostart in the Docker tab. Keep the template and flash backups private.
4. Check `docker logs --tail 30 yumas-archive` and archive a small test file.
   Successful transfers log the archive ID. An idle receiver can be silent.

### Existing Docker tab installation

Keep the existing container name, mounts and token. For a receiver named
`yumas-llm-archive`, inspect the actual archive mount before changing ownership.

```sh
docker inspect -f '{{range .Mounts}}{{if eq .Destination "/archive"}}{{.Source}}{{end}}{{end}}' yumas-llm-archive
```

Stop the receiver between transfers. Ensure UID 1000 can read the mounted
Python script and write to the dedicated archive directory. Earlier versions
created private folders and files as UID 99. On a dedicated archive only,
migrate those entries to 1000:100 to allow retries and size accounting.
In Advanced View replace the old user flag in Extra Parameters with
`--user=1000:100`. Apply the change and verify with
`docker exec yumas-llm-archive id`. For Compose installations, update any
existing PUID and PGID overrides and recreate the receiver.

### Compose or docker run

Use a private, dedicated share on persistent storage with appropriate array or
pool settings. Create the example Research share in Unraid first or substitute
an existing share. Use a single receiver per directory. Download only
`pull.py` and `compose.yaml` from this directory on GitHub into
`/mnt/user/appdata/yumas-archive`. Use trusted copies from GitHub, not files
served by the research machine. The example assumes Docker Compose on Unraid.

```sh
cd /mnt/user/appdata/yumas-archive
test -d /mnt/user/Research && mkdir -m 700 /mnt/user/Research/mcp-archive && chown 1000:100 /mnt/user/Research/mcp-archive
umask 077
nano .env
```

Put the following in that separate .env. Set PUID and PGID to the directory
owner and group if they differ from the example.

```dotenv
ARCHIVE_DIR=/mnt/user/Research/mcp-archive
RESEARCH_URL=http://RESEARCH_HOST_IP:18765
UNRAID_PULL_TOKEN=replace_with_the_same_dedicated_value
PUID=1000
PGID=100
MAX_TOTAL_GIB=100
MIN_FREE_GIB=10
```

```sh
chmod 600 .env
docker compose up -d
docker compose logs --tail=30 receiver
```

The receiver exposes no ports. Verify its logs and a small test transfer.
If the host has no Compose plugin, run this from the same directory instead.

```sh
docker run -d --name yumas-archive --restart unless-stopped \
  --user 1000:100 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 256m --env-file .env \
  --mount type=bind,src="$PWD/pull.py",dst=/pull.py,readonly \
  --mount type=bind,src=/mnt/user/Research/mcp-archive,dst=/archive \
  python:3.12-slim python -I -B /pull.py
docker logs --tail 30 yumas-archive
```

For docker run, adjust the literal mount and user flags to match your settings.
When updating the script, recreate the receiver to refresh its file mount.

## Operational limits and trust

- The queue is under state/outbox. It allows 10 GiB per file and 20 GiB of
  pending payloads. Keep sufficient free space for the snapshot. The MCP call
  waits for the local copy. A new submission gets a new ID even for the same
  file. Check pending transfers before resubmitting a timed-out request.
- The worker retries the first 16 pending entries each poll. A failed download
  starts over. An existing matching copy is acknowledged again without
  overwriting it. Check receiver logs if a transfer stays queued. Inspect
  hidden .mcp-* temporary files after abrupt shutdowns. The destination
  must support atomic no-replace renames or hard links.
- The receiver stops accepting new files at 10,000 entries, its configured
  byte budget or the free-space reserve. These are application checks, not
  filesystem quotas. No retention policy deletes archived results.
- Direct HTTP exposes the token and file contents to network observers.
  Use a trusted, restricted network or set RESEARCH_URL to a verified HTTPS
  proxy origin. Never reuse a NAS credential. A shared-host administrator
  can change the queue, hashes or acknowledgements. A checksum detects
  accidental corruption only. Treat every received file as untrusted data.
  Do not automatically execute or extract it. Keep independent backups.
