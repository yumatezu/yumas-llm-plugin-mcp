"""Run the tunnel and MCP under separate non-root identities."""
import os
import signal
import subprocess
import sys
import time
import threading
import stat
from pathlib import Path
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


def main(logs):
    uid = int(os.environ["RESEARCH_UID"])
    gid = int(os.environ["RESEARCH_GID"])
    tunnel_uid = 65534
    if uid <= 0 or gid <= 0 or uid == tunnel_uid:
        raise RuntimeError("Set a non-root research UID/GID distinct from tunnel UID 65534")

    validate_collectors(uid, gid)

    def private_home(name, owner, group):
        p = Path("/tmp") / name
        p.mkdir(mode=0o700, exist_ok=False)
        os.chown(p, owner, group)
        return str(p)

    research_home = private_home("research-home", uid, gid)
    tunnel_home = private_home("tunnel-home", tunnel_uid, tunnel_uid)
    base = {k: v for k, v in os.environ.items() if k in (
        "PATH", "LANG", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES",
        "NVIDIA_DRIVER_CAPABILITIES", "SSL_CERT_FILE", "SSL_CERT_DIR"
    )}
    enabled = os.getenv("CHATGPT_ENABLED", "true").strip().lower()
    if enabled not in ("true", "false"):
        raise RuntimeError("CHATGPT_ENABLED must be true or false")
    token = os.getenv("MCP_LOCAL_TOKEN", "") if enabled == "true" else ""
    hermes = os.getenv("HERMES_MCP_TOKEN", "")
    if enabled == "true" and not all((token, os.getenv("CONTROL_PLANE_API_KEY"),
                                      os.getenv("CONTROL_PLANE_TUNNEL_ID"))):
        raise RuntimeError("ChatGPT requires MCP_LOCAL_TOKEN and both control plane settings")
    if not (token or hermes):
        raise RuntimeError("Set HERMES_MCP_TOKEN when ChatGPT is disabled")
    if token == hermes:
        raise RuntimeError("Use separate tokens for ChatGPT and Hermes")
    pull = os.getenv("UNRAID_PULL_TOKEN", "")
    if pull and pull in (token, hermes):
        raise RuntimeError("Use a distinct Unraid pull token")
    for value in (token, hermes, pull):
        if value and (len(value) < 32 or not value.isascii()
                      or not value.isprintable() or " " in value):
            raise RuntimeError("Use at least 32 visible ASCII characters per MCP token")

    research_env = dict(base, HOME=research_home, PYTHONUNBUFFERED="1",
                        UNRAID_PULL_TOKEN=pull, MCP_LOCAL_TOKEN=token, HERMES_MCP_TOKEN=hermes,
                        MAX_JOB_SECONDS=os.getenv("MAX_JOB_SECONDS", "21600"),
                        MAX_JOBS=os.getenv("MAX_JOBS", "1"))
    if os.getenv("OLLAMA_BASE_URL"):
        research_env["OLLAMA_BASE_URL"] = os.environ["OLLAMA_BASE_URL"]
    if token:
        tunnel_env = dict(base, HOME=tunnel_home,
                          CONTROL_PLANE_API_KEY=os.environ["CONTROL_PLANE_API_KEY"],
                          CONTROL_PLANE_TUNNEL_ID=os.environ["CONTROL_PLANE_TUNNEL_ID"],
                          MCP_SERVER_URL="http://127.0.0.1:18765/mcp",
                          MCP_EXTRA_HEADERS="X-Research-Token: " + token,
                          MCP_OAUTH_DISCOVERY="disabled",
                          MCP_STARTUP_WAIT_TIMEOUT="60s",
                          LOG_LEVEL="info", LOG_FORMAT="json")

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
        logs.write("supervisor", f"Started {component} (PID {proc.pid})")
        return proc

    collectors = {"docker-stats": ("docker_stats", 0), "gpu-labels": ("gpu_labels", 65532)}

    def schedule(name, reason):
        count = min(failures.get(name, 0) + 1, 7)
        failures[name] = count
        delay = min(60, 2 ** (count - 1))
        retry[name] = time.monotonic() + delay
        logs.write("supervisor", f"{name} {reason}. Retrying in {delay}s")

    def start_collector(name):
        script, owner = collectors[name]
        try:
            launch(name, [sys.executable, "-IBu", f"/opt/research/{script}.py"],
                   base, owner, owner, "/")
        except OSError as exc:
            schedule(name, type(exc).__name__)

    exit_code = 0
    try:
        for name in collectors:
            start_collector(name)
        launch("mcp", [sys.executable, "/opt/research/server.py"], research_env, uid, gid, "/workspace")
        if token:
            launch("tunnel", ["/usr/local/bin/tunnel-client", "run"], tunnel_env,
                   tunnel_uid, tunnel_uid, tunnel_home)
        while not stopping:
            for name, deadline in list(retry.items()):
                if time.monotonic() >= deadline:
                    del retry[name]
                    start_collector(name)
            exited = [(name, code) for name, p in children if (code := p.poll()) is not None]
            for name, code in exited[:]:
                if name in collectors:
                    # Never tear down a running experiment for a collector failure.
                    if time.monotonic() - started[name] >= 60:
                        failures.pop(name, None)
                    schedule(name, f"exited ({code})")
                    children[:] = [(n, p) for n, p in children if n != name]
                    exited.remove((name, code))
            if exited:
                logs.write("supervisor", f"Service exited: {exited}; restarting container")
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
        logs.write("supervisor", f"Services stopped; exit code {exit_code}")
    return exit_code

if __name__ == "__main__":
    # This named Docker volume is dedicated to logs. Never write root-owned
    # service logs into the research user's writable workspace/state mounts.
    info = LOG_DIR.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("Service log directory must be root-owned and not group/other-writable")
    # Allow the configured research group to read files; the directory and
    # its contents are writable only by the supervisor.
    log_gid = int(os.environ["RESEARCH_GID"])
    if log_gid <= 0:
        raise RuntimeError("Set a non-root research GID")
    os.chown(LOG_DIR, 0, log_gid)
    os.chmod(LOG_DIR, 0o750)
    logs = ServiceLogs(LOG_DIR, secrets=(
        os.environ.get("UNRAID_PULL_TOKEN"),
        os.environ.get("HERMES_MCP_TOKEN"), os.environ.get("MCP_LOCAL_TOKEN"), os.environ.get("CONTROL_PLANE_API_KEY"),
        os.environ.get("CONTROL_PLANE_TUNNEL_ID"),
    ))
    logs.write("supervisor", "Starting yumas-llm-plugin-mcp")
    try:
        code = main(logs)
    except Exception as exc:
        logs.write("supervisor", f"Service startup or runtime failure: {type(exc).__name__}: {exc}")
        code = 1
    finally:
        logs.close()
    sys.exit(code)
