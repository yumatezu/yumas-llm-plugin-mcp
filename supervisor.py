"""Run one container's processes under separate non-root identities.

The research role owns MCP, jobs and monitoring. The chatgpt, hermes and claude
roles each run a gateway for one assistant, plus its tunnel if it has one.
"""
import os
import signal
import subprocess
import sys
import time
import threading
import stat
from collections import namedtuple
from pathlib import Path
import claude_access
from service_logs import LOG_DIR, ServiceLogs

def validate_collectors(uid, gid):
    if uid == 65532 or gid == 65532:
        raise RuntimeError("UID and GID 65532 are reserved for GPU monitoring")
    for path, group, mode in (("/opt/docker-private", 0, 0o700),
                              ("/opt/gpu-private", 65532, 0o710)):
        info = Path(path).lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or
                info.st_gid != group or stat.S_IMODE(info.st_mode) != mode):
            raise RuntimeError(f"Invalid collector directory permissions: {path}")
    for path, owner in (("/gpu-labels", 65532), ("/docker-stats", 0)):
        info = Path(path).lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
            raise RuntimeError(f"Invalid snapshot directory permissions: {path}")


GATEWAY_UID = 65534
TUNNEL_UID = 65533
Service = namedtuple("Service", "name argv env uid gid cwd restartable")
# Log files written by each role. The first receives the role's own messages.
ROLES = {"research": ("supervisor", "mcp", "gpu-labels", "docker-stats"),
         "chatgpt": ("chatgpt", "tunnel"), "hermes": ("hermes",),
         "claude": ("claude", "claude-tunnel")}


def base_env():
    return {k: v for k, v in os.environ.items() if k in (
        "PATH", "LANG", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES",
        "NVIDIA_DRIVER_CAPABILITIES", "SSL_CERT_FILE", "SSL_CERT_DIR")}


def private_home(name, owner, group):
    p = Path("/tmp") / name
    p.mkdir(mode=0o700, exist_ok=False)
    os.chown(p, owner, group)
    return str(p)


def flag(name, default):
    value = os.getenv(name, default).strip().lower()
    if value not in ("true", "false"):
        raise RuntimeError(f"{name} must be true or false")
    return value == "true"


def tokens(*names, required=()):
    values = {name: os.getenv(name, "") for name in names}
    for name in required:
        if not values[name]:
            raise RuntimeError(f"Set {name}")
    present = [value for value in values.values() if value]
    if len(set(present)) != len(present):
        raise RuntimeError("Use a separate value for each of " + ", ".join(names))
    if any(len(v) < 32 or not v.isascii() or not v.isprintable() or " " in v for v in present):
        raise RuntimeError("Use at least 32 visible ASCII characters per MCP token")
    return tuple(values.values())


def research_services():
    uid = int(os.environ["RESEARCH_UID"])
    gid = int(os.environ["RESEARCH_GID"])
    if uid <= 0 or gid <= 0 or uid == 65534:
        raise RuntimeError("Set a non-root research UID/GID distinct from UID 65534")
    validate_collectors(uid, gid)
    local, pull = tokens("MCP_LOCAL_TOKEN", "UNRAID_PULL_TOKEN", required=("MCP_LOCAL_TOKEN",))
    base = base_env()
    env = dict(base, HOME=private_home("research-home", uid, gid), PYTHONUNBUFFERED="1",
               UNRAID_PULL_TOKEN=pull, MCP_LOCAL_TOKEN=local,
               MAX_JOB_SECONDS=os.getenv("MAX_JOB_SECONDS", "21600"),
               MAX_JOBS=os.getenv("MAX_JOBS", "1"))
    if os.getenv("OLLAMA_BASE_URL"):
        env["OLLAMA_BASE_URL"] = os.environ["OLLAMA_BASE_URL"]
    # Collectors restart alone. They never interrupt a running experiment.
    return [Service("docker-stats", [sys.executable, "-IBu", "/opt/research/docker_stats.py"],
                    base, 0, 0, "/", True),
            Service("gpu-labels", [sys.executable, "-IBu", "/opt/research/gpu_labels.py"],
                    base, 65532, 65532, "/", True),
            Service("mcp", [sys.executable, "/opt/research/server.py"], env, uid, gid, "/workspace", False)]


def gateway(role, local, **extra):
    home = private_home("gateway-home", GATEWAY_UID, GATEWAY_UID)
    return Service(role, [sys.executable, "/opt/research/gateway.py"],
                   dict(base_env(), HOME=home, PYTHONUNBUFFERED="1", GATEWAY_CLIENT=role,
                        MCP_LOCAL_TOKEN=local, **extra),
                   GATEWAY_UID, GATEWAY_UID, "/", False)


def tunnel(name, argv, **extra):
    home = private_home("tunnel-home", TUNNEL_UID, TUNNEL_UID)
    return Service(name, argv, dict(base_env(), HOME=home, **extra), TUNNEL_UID, TUNNEL_UID, home, True)


def chatgpt_services():
    if not flag("CHATGPT_ENABLED", "true"):
        return []
    local, = tokens("MCP_LOCAL_TOKEN", required=("MCP_LOCAL_TOKEN",))
    if not (os.getenv("CONTROL_PLANE_API_KEY") and os.getenv("CONTROL_PLANE_TUNNEL_ID")):
        raise RuntimeError("ChatGPT requires both control plane settings")
    return [gateway("chatgpt", local),
            tunnel("tunnel", ["/usr/local/bin/tunnel-client", "run"],
                   CONTROL_PLANE_API_KEY=os.environ["CONTROL_PLANE_API_KEY"],
                   CONTROL_PLANE_TUNNEL_ID=os.environ["CONTROL_PLANE_TUNNEL_ID"],
                   MCP_SERVER_URL="http://127.0.0.1:18765/mcp",
                   MCP_EXTRA_HEADERS="X-Research-Token: " + local,
                   MCP_OAUTH_DISCOVERY="disabled",
                   MCP_STARTUP_WAIT_TIMEOUT="60s",
                   LOG_LEVEL="info", LOG_FORMAT="json")]


def hermes_services():
    # Without a Hermes token this still serves the Unraid archive endpoint.
    local, token = tokens("MCP_LOCAL_TOKEN", "HERMES_MCP_TOKEN", required=("MCP_LOCAL_TOKEN",))
    return [gateway("hermes", local, GATEWAY_TOKEN=token)]


def claude_services():
    if not flag("CLAUDE_ENABLED", "false"):
        return []
    local, token = tokens("MCP_LOCAL_TOKEN", "CLAUDE_MCP_TOKEN", required=("MCP_LOCAL_TOKEN",))
    access = claude_access.settings(os.environ)
    key = os.getenv("CLAUDE_TUNNEL_TOKEN", "")
    if bool(key) != bool(access):
        raise RuntimeError("Claude cloud access requires CLAUDE_TUNNEL_TOKEN and all CLAUDE_ACCESS settings")
    if not (token or access):
        raise RuntimeError("Claude requires CLAUDE_MCP_TOKEN or the Cloudflare Access settings")
    services = [gateway("claude", local, GATEWAY_TOKEN=token,
                        **dict(zip(claude_access.SETTINGS, access or ())))]
    if key:
        services.append(tunnel("claude-tunnel", [
            "/usr/local/bin/cloudflared", "tunnel", "--no-autoupdate",
            "--metrics", "127.0.0.1:20241", "run"], TUNNEL_TOKEN=key))
    return services


def main(logs, role="research"):
    services = {s.name: s for s in globals()[role + "_services"]()}
    note = ROLES[role][0]

    children = []
    readers = []
    retry = {}
    failures = {}
    started = {}
    stopping = False

    def shutdown(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    def launch(component, argv, env, user, group, cwd):
        # Popen changes cwd before dropping UID/GID on POSIX. The restricted
        # supervisor cannot traverse another UID's private (0700) directory.
        # Start in a public directory and change cwd after the identity switch.
        bootstrap = (
            "import os, sys; "
            "os.chdir(sys.argv[1]); "
            "os.execvpe(sys.argv[2], sys.argv[2:], os.environ)"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", bootstrap, cwd, *argv],
            env=env, user=user, group=group, extra_groups=[],
            cwd="/", start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        children.append((component, proc))
        started[component] = time.monotonic()
        readers[:] = [r for r in readers if r.is_alive()]
        reader = threading.Thread(target=logs.capture, args=(component, proc.stdout), daemon=True)
        readers.append(reader)
        reader.start()
        logs.write(note, f"Started {component} (PID {proc.pid})")
        return proc

    def schedule(name, reason):
        count = min(failures.get(name, 0) + 1, 7)
        failures[name] = count
        delay = min(60, 2 ** (count - 1))
        retry[name] = time.monotonic() + delay
        logs.write(note, f"{name} {reason}. Retrying in {delay}s")

    def start(name):
        service = services[name]
        try:
            launch(*service[:-1])
        except OSError as exc:
            if not service.restartable:
                raise
            schedule(name, type(exc).__name__)

    exit_code = 0
    try:
        if not services:
            # Exiting would make Docker restart the container forever.
            logs.write(note, f"{role} is disabled")
        for name in services:
            start(name)
        while not stopping:
            for name, deadline in list(retry.items()):
                if time.monotonic() >= deadline:
                    del retry[name]
                    start(name)
            exited = [(name, code) for name, p in children if (code := p.poll()) is not None]
            for name, code in exited[:]:
                if services[name].restartable:
                    if time.monotonic() - started[name] >= 60:
                        failures.pop(name, None)
                    schedule(name, f"exited ({code})")
                    children[:] = [(n, p) for n, p in children if n != name]
                    exited.remove((name, code))
            if exited:
                logs.write(note, f"Service exited: {exited}; restarting container")
                exit_code = 1
                break
            time.sleep(0.5)
    finally:
        for _, p in children:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + 5
        for _, p in children:
            try:
                p.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
        for reader in readers:
            reader.join(timeout=1)
        logs.write(note, f"Services stopped; exit code {exit_code}")
    return exit_code

def prepare_log_directory(role):
    # This named volume is dedicated to logs. Never write root-owned service
    # logs into the research user's writable workspace/state mounts.
    info = LOG_DIR.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("Service log directory must be root-owned and not group/other-writable")
    if role == "research":
        # Let the research group read the files. Only supervisors write them.
        log_gid = int(os.environ["RESEARCH_GID"])
        if log_gid <= 0:
            raise RuntimeError("Set a non-root research GID")
        os.chown(LOG_DIR, 0, log_gid)
        os.chmod(LOG_DIR, 0o750)


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else "research"
    if role not in ROLES:
        raise SystemExit("Unknown role")
    prepare_log_directory(role)
    logs = ServiceLogs(LOG_DIR, components=ROLES[role], secrets=[os.environ.get(name) for name in (
        "UNRAID_PULL_TOKEN", "MCP_LOCAL_TOKEN", "HERMES_MCP_TOKEN", "CLAUDE_MCP_TOKEN",
        "CLAUDE_TUNNEL_TOKEN", "CONTROL_PLANE_API_KEY", "CONTROL_PLANE_TUNNEL_ID")])
    logs.write(ROLES[role][0], f"Starting yumas-llm-plugin-mcp ({role})")
    try:
        code = main(logs, role)
    except Exception as exc:
        logs.write(ROLES[role][0], f"Service startup or runtime failure: {type(exc).__name__}: {exc}")
        code = 1
    finally:
        logs.close()
    sys.exit(code)
