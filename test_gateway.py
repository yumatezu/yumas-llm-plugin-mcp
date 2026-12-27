"""Per-assistant gateways: credentials, isolation, forwarding and supervision."""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

import claude_access
import gateway
import supervisor

HERE = Path(__file__).parent
INTERNAL, HERMES, CLAUDE, PULL = ("a" * 64, "b" * 64, "d" * 64, "c" * 64)
TEAM, AUD, EMAIL = "lab.cloudflareaccess.com", "e" * 64, "operator@example.com"
ACCESS = dict(zip(claude_access.SETTINGS, (TEAM, AUD, EMAIL)))
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CHATGPT = {"X-Research-Token": INTERNAL}
ACCEPT = {"Accept": "application/json, text/event-stream"}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


def bearer(token):
    return {"Authorization": "Bearer " + token}


def assertion(key=KEY, **changes):
    now = int(time.time())
    claims = dict(iss="https://" + TEAM, aud=[AUD], email=EMAIL, iat=now, exp=now + 300)
    claims.update(changes)
    claims = {k: v for k, v in claims.items() if v is not None}
    return {"Cf-Access-Jwt-Assertion": jwt.encode(claims, key, algorithm="RS256")}


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.seen = []

    def client(self, name, port=gateway.PORT, upstream=None, **env):
        def respond(request):
            self.seen.append(request)
            return httpx.Response(200, stream=httpx.ByteStream(b'{"ok": true}'),
                                  headers={"Content-Type": "application/json", "Mcp-Session-Id": "s"})
        keys = Mock()
        keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=KEY.public_key())
        self.keys = keys
        with patch("jwt.PyJWKClient", return_value=keys):
            app = gateway.Gateway({"GATEWAY_CLIENT": name, "MCP_LOCAL_TOKEN": INTERNAL, **env},
                                  transport=httpx.MockTransport(upstream or respond))
        return TestClient(app, base_url=f"http://127.0.0.1:{port}")

    def status(self, client, headers, path="/mcp"):
        return client.post(path, headers=headers, json=LIST).status_code

    def test_each_gateway_accepts_only_its_own_credential(self):
        accepted = {"chatgpt": CHATGPT, "hermes": bearer(HERMES), "claude": bearer(CLAUDE)}
        for name, token in (("chatgpt", ""), ("hermes", HERMES), ("claude", CLAUDE)):
            with self.client(name, GATEWAY_TOKEN=token) as client:
                for owner, headers in accepted.items():
                    self.assertEqual(self.status(client, headers), 200 if owner == name else 401, (name, owner))
                self.assertEqual(self.status(client, {}), 401)
                self.assertEqual(self.status(client, {**CHATGPT, **bearer(HERMES)}), 401)
                self.assertEqual(self.status(client, list(accepted[name].items()) * 2), 401)
                self.assertEqual(self.status(client, accepted[name], "/other"), 404)

    def test_rotated_or_empty_token(self):
        for name in ("hermes", "claude"):
            for current in ("", "f" * 64):
                with self.client(name, GATEWAY_TOKEN=current) as client:
                    for headers in (bearer(HERMES), bearer(CLAUDE), bearer(""), bearer(INTERNAL)):
                        self.assertEqual(self.status(client, headers), 401)

    def test_credentials_stop_at_the_gateway(self):
        spoof = {"X-Research-Client": "chatgpt", "Cookie": "CF_Authorization=x", "Mcp-Protocol-Version": "2025-06-18"}
        with self.client("claude", GATEWAY_TOKEN=CLAUDE) as client:
            response = client.post("/mcp?a=1", headers={**bearer(CLAUDE), **spoof}, json=LIST)
        self.assertEqual(response.headers["mcp-session-id"], "s")
        sent, = self.seen
        self.assertEqual(str(sent.url), "http://research:18765/mcp?a=1")
        self.assertEqual(sent.headers["x-research-token"], INTERNAL)
        self.assertEqual(sent.headers.get_list("x-research-client"), ["claude"])
        self.assertEqual(sent.headers["mcp-protocol-version"], "2025-06-18")
        self.assertFalse({"authorization", "cookie"} & set(sent.headers))
        self.assertEqual(json.loads(sent.content), LIST)

    def test_research_unavailable(self):
        def down(request):
            raise httpx.ConnectError("refused")
        with self.client("hermes", upstream=down, GATEWAY_TOKEN=HERMES) as client:
            self.assertEqual(self.status(client, bearer(HERMES)), 502)

    def test_archive_passes_through_hermes_only(self):
        with self.client("hermes") as client:
            client.get("/archive/pending", headers={**bearer(PULL), **CHATGPT, "X-Archive-Layout": "chat-v1"})
        sent, = self.seen
        self.assertEqual(sent.headers["authorization"], "Bearer " + PULL)
        self.assertEqual(sent.headers["x-archive-layout"], "chat-v1")
        self.assertNotIn("x-research-token", sent.headers)
        for name, port in (("claude", gateway.PORT), ("claude", claude_access.PORT), ("chatgpt", gateway.PORT)):
            with self.client(name, port, **(ACCESS if name == "claude" else {})) as client:
                self.assertEqual(client.get("/archive/pending", headers={**assertion(), **bearer(PULL)}).status_code, 404)

    def test_rejects_bad_configuration(self):
        for env in (dict(GATEWAY_TOKEN="short"), dict(MCP_LOCAL_TOKEN="short"),
                    dict(ACCESS, CLAUDE_ACCESS_EMAIL=""), dict(ACCESS, CLAUDE_ACCESS_AUD="x"),
                    dict(ACCESS, CLAUDE_ACCESS_TEAM_DOMAIN="evil.example/?.cloudflareaccess.com")):
            with self.subTest(env), self.assertRaises(RuntimeError):
                self.client("claude", **env)

    def test_access_identity(self):
        with self.client("claude", claude_access.PORT, **ACCESS) as client:
            self.assertEqual(self.status(client, assertion()), 200)
            self.assertEqual(self.status(client, assertion(email=EMAIL.upper())), 200)
            # Access may forward the client's own OAuth token as well.
            self.assertEqual(self.status(client, {**assertion(), **bearer("opaque")}), 200)
            now = int(time.time())
            unsigned = jwt.encode(dict(iss="https://" + TEAM, aud=AUD, email=EMAIL, iat=now, exp=now + 300),
                                  None, algorithm="none")
            for bad in ({}, assertion(OTHER_KEY), assertion(aud=["f" * 64]), assertion(exp=now - 60),
                        assertion(iss="https://other.cloudflareaccess.com"), assertion(exp=None),
                        assertion(email="other@example.com"), assertion(email=None),
                        {"Cf-Access-Jwt-Assertion": unsigned}, {"Cf-Access-Jwt-Assertion": "junk"},
                        {"Cf-Access-Authenticated-User-Email": EMAIL}, list(assertion().items()) * 2):
                with self.subTest(bad):
                    self.assertEqual(self.status(client, bad), 403)

    def test_static_tokens_do_not_work_on_the_public_listener(self):
        with self.client("claude", claude_access.PORT, GATEWAY_TOKEN=CLAUDE, **ACCESS) as client:
            self.assertEqual(self.status(client, bearer(CLAUDE)), 403)
            self.assertEqual(self.status(client, CHATGPT), 403)
        with self.client("claude", GATEWAY_TOKEN=CLAUDE, **ACCESS) as client:
            self.assertEqual(self.status(client, assertion()), 401)

    def test_key_outage_is_not_a_login_failure(self):
        with self.client("claude", claude_access.PORT, **ACCESS) as client:
            self.keys.get_signing_key_from_jwt.side_effect = jwt.PyJWKClientConnectionError("down")
            self.assertEqual(self.status(client, assertion()), 503)


class HandoffTests(unittest.TestCase):
    """Real gateway processes in front of one real research server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.http = httpx.Client(headers=ACCEPT, trust_env=False, timeout=30)
        self.addCleanup(self.http.close)
        source = (HERE / "server.py").read_text()
        for name in ("workspace", "state"):
            source = source.replace(f"Path('/{name}')", f"Path({str(self.root / name)!r})")
        (self.root / "workspace").mkdir()
        self.research = self.spawn(source, MCP_LOCAL_TOKEN=INTERNAL, UNRAID_PULL_TOKEN=PULL)

    def spawn(self, source, public=0, **env):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        script = self.root / f"process-{port}.py"
        script.write_text(source.replace("18765", str(port)))
        process = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=dict(os.environ, PYTHONPATH=str(HERE), **env))
        def stop():
            process.kill()
            process.wait()
        self.addCleanup(stop)
        for _ in range(100):
            try:
                self.http.get(f"http://127.0.0.1:{port}/mcp")
                return port
            except httpx.TransportError:
                self.assertIsNone(process.poll())
                time.sleep(0.1)
        self.fail("Process did not start")

    def call(self, port, headers, tool, **arguments):
        response = self.http.post(f"http://127.0.0.1:{port}/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertFalse(result["isError"], result)
        text = result["content"][0]["text"]
        return json.loads(text) if text.startswith("{") else text

    def test_assistants_continue_each_others_work(self):
        origin = f"http://127.0.0.1:{self.research}"
        source = (HERE / "gateway.py").read_text().replace('"http://research:18765"', repr(origin))
        chatgpt = self.spawn(source, GATEWAY_CLIENT="chatgpt", MCP_LOCAL_TOKEN=INTERNAL), CHATGPT
        hermes = self.spawn(source, GATEWAY_CLIENT="hermes", MCP_LOCAL_TOKEN=INTERNAL, GATEWAY_TOKEN=HERMES), bearer(HERMES)
        claude = self.spawn(source, GATEWAY_CLIENT="claude", MCP_LOCAL_TOKEN=INTERNAL, GATEWAY_TOKEN=CLAUDE), bearer(CLAUDE)

        self.call(*chatgpt, "write_file", filename="study/run.py", content="open('study/out.txt', 'w').write('42')")
        job = self.call(*claude, "execute_python", script="study/run.py")["job_id"]
        for _ in range(100):
            status = self.call(*hermes, "get_job_status", job_id=job)
            if status["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual((status["state"], status["client"]), ("completed", "claude"))
        self.assertEqual(self.call(*hermes, "read_file", filename="study/out.txt"), "42")

        archive = f"http://127.0.0.1:{hermes[0]}/archive/pending"
        self.assertEqual(self.http.get(archive, headers=bearer(PULL)).json(), [])
        self.assertEqual(self.http.get(archive, headers=bearer(HERMES)).status_code, 401)


class SupervisorTests(unittest.TestCase):
    def run_supervisor(self, role, polls=None, **env):
        base = dict(MCP_LOCAL_TOKEN=INTERNAL)
        children = []

        def spawn(*args, **kwargs):
            child = Mock()
            child.poll.return_value = 0
            if polls:
                child.poll.side_effect = polls(len(children))
            children.append(child)
            return child

        now = [0]

        def sleep(seconds):
            now[0] += seconds
            if not children:
                stop, = [c.args[1] for c in handler.call_args_list[:1]]
                stop(None, None)

        with patch.dict(os.environ, {**base, **env}, clear=True), \
                patch("supervisor.Path.mkdir"), patch("supervisor.os.chown"), patch("supervisor.signal.signal") as handler, \
                patch("supervisor.threading.Thread"), \
                patch("supervisor.time.sleep", side_effect=sleep), \
                patch("supervisor.time.monotonic", side_effect=lambda: now[0]), \
                patch("supervisor.subprocess.Popen", side_effect=spawn) as launch:
            supervisor.main(Mock(), role)
        return launch.call_args_list

    def test_chatgpt_keeps_its_tunnel_settings(self):
        env = dict(CONTROL_PLANE_API_KEY="openai-key", CONTROL_PLANE_TUNNEL_ID="openai-id")
        calls = self.run_supervisor("chatgpt", **env)
        self.assertEqual([c.kwargs["user"] for c in calls], [65534, 65533])
        proxy, tunnel = (c.kwargs["env"] for c in calls)
        self.assertNotIn("openai-key", proxy.values())
        self.assertEqual(tunnel["MCP_SERVER_URL"], "http://127.0.0.1:18765/mcp")
        self.assertEqual(tunnel["MCP_EXTRA_HEADERS"], "X-Research-Token: " + INTERNAL)
        self.assertEqual({k: tunnel[k] for k in env}, env)

    def test_claude_routes(self):
        calls = self.run_supervisor("claude", CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN=CLAUDE)
        self.assertEqual([c.kwargs["env"]["GATEWAY_TOKEN"] for c in calls], [CLAUDE])
        calls = self.run_supervisor("claude", CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN=CLAUDE,
                                    CLAUDE_TUNNEL_TOKEN="cf-token", **ACCESS)
        proxy, tunnel = (c.kwargs["env"] for c in calls)
        self.assertEqual({k: proxy[k] for k in ACCESS}, ACCESS)
        self.assertNotIn("cf-token", proxy.values())
        self.assertEqual(tunnel["TUNNEL_TOKEN"], "cf-token")
        self.assertFalse({CLAUDE, INTERNAL} & set(tunnel.values()))
        self.assertNotIn("cf-token", " ".join(calls[1].args[0]))

    def test_disabled_assistants_idle(self):
        self.assertEqual(self.run_supervisor("chatgpt", CHATGPT_ENABLED="false"), [])
        self.assertEqual(self.run_supervisor("claude", CLAUDE_MCP_TOKEN=CLAUDE), [])

    def test_invalid_configuration(self):
        for role, env in (("claude", dict(CLAUDE_ENABLED="yes")), ("claude", dict(CLAUDE_ENABLED="true")),
                          ("claude", dict(CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN="short")),
                          ("claude", dict(CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN=INTERNAL)),
                          ("claude", dict(CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN=CLAUDE, CLAUDE_TUNNEL_TOKEN="cf")),
                          ("claude", dict(CLAUDE_ENABLED="true", CLAUDE_MCP_TOKEN=CLAUDE, **ACCESS)),
                          ("hermes", dict(HERMES_MCP_TOKEN=INTERNAL)), ("hermes", dict(MCP_LOCAL_TOKEN="")),
                          ("chatgpt", {}), ("chatgpt", dict(CONTROL_PLANE_API_KEY="key"))):
            with self.subTest(role=role, env=env), self.assertRaises(RuntimeError):
                self.run_supervisor(role, **env)

    def test_tunnel_failure_restarts_only_the_tunnel(self):
        def polls(index):
            return [None] * 3 + [0] * 9 if index == 0 else [1] * 12
        for role, env in (("claude", dict(CLAUDE_ENABLED="true", CLAUDE_TUNNEL_TOKEN="cf", **ACCESS)),
                          ("chatgpt", dict(CONTROL_PLANE_API_KEY="k", CONTROL_PLANE_TUNNEL_ID="i"))):
            calls = self.run_supervisor(role, polls, **env)
            self.assertEqual([c.kwargs["user"] for c in calls], [65534, 65533, 65533])


class ImageTests(unittest.TestCase):
    def test_build_context_contains_every_copied_module(self):
        allowed = set((HERE / ".dockerignore").read_text().split())
        copies = re.findall(r"^COPY (?!--from)(?:--\S+ )?(.+) \S+$", (HERE / "Dockerfile").read_text(), re.M)
        names = {name for line in copies for name in line.split()}
        self.assertIn("gateway.py", names)
        self.assertEqual({n for n in names if "!" + n not in allowed}, set())


if __name__ == "__main__":
    unittest.main()
