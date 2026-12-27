# Claude clients

Claude has its own container, `claude`. It shares the tools, workspace and job
list with ChatGPT and Hermes. See [Containers](CONTAINERS.md). It is off until `CLAUDE_ENABLED=true`. There are two independent routes.

| Client | Route | Needs |
| --- | --- | --- |
| Claude Code | Loopback or SSH | `CLAUDE_MCP_TOKEN` |
| Claude Desktop, local server | Loopback or SSH, stdio bridge | `CLAUDE_MCP_TOKEN`, Node.js |
| claude.ai web, mobile, Desktop connector | Cloudflare Tunnel and Access | A domain on Cloudflare and four settings |

Start with the first route. It opens nothing to the internet. Every credential
grants arbitrary Python execution, so each route is for the single operator.

## Claude Code and Claude Desktop

On the server, add to `.env`, then recreate only the Claude container. Running
jobs continue.

```sh
CLAUDE_ENABLED=true
CLAUDE_MCP_TOKEN=   # openssl rand -hex 32, different from every other token
```

```sh
docker compose up -d claude
```

Claude's local port is **18767**. On another computer, keep this forward running.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18767:127.0.0.1:18767 user@gpu-host
```

**Claude Code.** Export `CLAUDE_MCP_TOKEN` in your shell profile, then run this.
Keep the single quotes so the file stores the variable name and not the token.

```sh
claude mcp add --scope user --transport http research-server-rtx6000 \
  http://127.0.0.1:18767/mcp --header 'Authorization: Bearer ${CLAUDE_MCP_TOKEN}'
claude mcp list
```

For one project only, copy `claude.mcp.example.json` to `.mcp.json` there. Claude
Code asks you to approve a project server the first time.

**Claude Desktop.** Merge `claude_desktop_config.example.json` into
`claude_desktop_config.json` and restart the app. The file holds the token, so
keep it private. `mcp-remote` is a third-party npm package that sees the token.
The version is pinned. Review it before upgrading.

## claude.ai through Cloudflare

Claude's cloud connects from Anthropic's servers, so it needs a public HTTPS
address. cloudflared makes outbound connections only, and Cloudflare Access
handles OAuth sign-in before a request reaches this host. The server then checks
the signed Access assertion and your email itself.

**Get permission from whoever runs the lab network first.** This gives an
internet-reachable identity Python execution on a shared university machine.

1. In Cloudflare Zero Trust, create an Access **self-hosted application** for
   the whole hostname, such as `research-mcp.example.com`, with no path. Add one
   Allow policy for your email. Use a login method with two-factor authentication.
2. In its advanced settings turn on **Managed OAuth**. Under allowed redirect
   URIs add `https://claude.ai/api/mcp/auth_callback`. Leave localhost and
   loopback clients off. Copy the application's AUD tag.
3. Create a remotely managed tunnel. Route the same hostname to
   `http://127.0.0.1:18766`. Do not use 18765. Copy the tunnel token.
4. Add these to `.env` with `CLAUDE_ENABLED=true` and run `docker compose up -d claude`.
   `CLAUDE_MCP_TOKEN` can stay empty if you only use this route.

   ```sh
   CLAUDE_TUNNEL_TOKEN=
   CLAUDE_ACCESS_TEAM_DOMAIN=yourteam.cloudflareaccess.com
   CLAUDE_ACCESS_AUD=
   CLAUDE_ACCESS_EMAIL=you@example.com
   ```

5. Check `curl -i https://research-mcp.example.com/mcp`. Expect a 401 whose
   `WWW-Authenticate` header points to OAuth metadata. If you see `Forbidden`
   from this server instead, Access is not protecting the hostname. Stop and fix it.
6. In Claude, add a custom connector with URL
   `https://research-mcp.example.com/mcp`, sign in and ask for `get_system_info`.
   If Claude asks for the OAuth client type, choose automatic registration.
   Leave tools that run code or change files on "ask first".

cloudflared needs outbound port 7844, UDP or TCP. Check
`get_service_logs(component="claude-tunnel")` or `docker compose logs claude`.

Port 18766 listens on loopback inside the Claude container and is not published. It
serves `/mcp` only and accepts Access assertions only. Static tokens and the
Unraid archive endpoint do not work there.

## Rotate, revoke and disable

- **Static token:** replace `CLAUDE_MCP_TOKEN`, then `docker compose up -d claude`.
- **claude.ai:** revoke the session in Cloudflare Access. Access tokens already
  issued can last until they expire. To cut access at once, run
  `docker compose stop claude`.
- **All of Claude:** set `CLAUDE_ENABLED=false`, then `docker compose up -d claude`.

None of these touch running jobs, ChatGPT or Hermes. If cloudflared fails it
restarts alone, with delays up to 60 seconds.

Research jobs cannot read Claude's tokens, but every assistant can run code that
reads or changes the shared workspace. Separate containers give separate
management, not protection from each other's jobs.
