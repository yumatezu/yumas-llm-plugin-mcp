"""Run the tunnel and MCP under separate non-root identities."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

uid = int(os.environ["RESEARCH_UID"])
gid = int(os.environ["RESEARCH_GID"])
tunnel_uid = 65534
if uid <= 0 or gid <= 0 or uid == tunnel_uid:
    raise RuntimeError("Set a non-root research UID/GID distinct from tunnel UID 65534")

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
token = os.environ["MCP_LOCAL_TOKEN"]
if len(token) < 32:
    raise RuntimeError("MCP token must be at least 32 bytes")

research_env = dict(base, HOME=research_home, PYTHONUNBUFFERED="1",
                    MCP_LOCAL_TOKEN=token,
                    MAX_JOB_SECONDS=os.getenv("MAX_JOB_SECONDS", "21600"),
                    MAX_JOBS=os.getenv("MAX_JOBS", "1"))
tunnel_env = dict(base, HOME=tunnel_home,
                  CONTROL_PLANE_API_KEY=os.environ["CONTROL_PLANE_API_KEY"],
                  CONTROL_PLANE_TUNNEL_ID=os.environ["CONTROL_PLANE_TUNNEL_ID"],
                  MCP_SERVER_URL="http://127.0.0.1:18765/mcp",
                  MCP_EXTRA_HEADERS="X-Research-Token: " + token,
                  MCP_OAUTH_DISCOVERY="disabled",
                  MCP_STARTUP_WAIT_TIMEOUT="60s",
                  LOG_LEVEL="info", LOG_FORMAT="json")

children = []
stopping = False

def shutdown(signum, frame):
    global stopping
    stopping = True

signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT, shutdown)

def launch(argv, env, user, group, cwd):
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
    )
    children.append(proc)
    return proc

exit_code = 0
try:
    launch([sys.executable, "/opt/research/server.py"], research_env, uid, gid, "/workspace")
    launch(["/usr/local/bin/tunnel-client", "run"], tunnel_env,
           tunnel_uid, tunnel_uid, tunnel_home)
    while not stopping:
        if any(p.poll() is not None for p in children):
            print("A service exited; restarting the combined container.", flush=True)
            exit_code = 1
            break
        time.sleep(0.5)
finally:
    for p in children:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 5
    for p in children:
        try:
            p.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
sys.exit(exit_code)
