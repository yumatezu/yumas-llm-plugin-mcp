"""Exercise both client paths against the actual Streamable HTTP app."""
import os
import json
import time
from gpu_labels import collect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

CHATGPT = "a" * 64
HERMES = "b" * 64
LOCAL = {"X-Research-Token": CHATGPT}
BEARER = {"Authorization": "Bearer " + HERMES}


class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = Path(__file__).with_name("server.py").read_text()
        for directory in ("workspace", "state"):
            source = source.replace(f"Path('/{directory}')", f"Path({tmp.name!r})")
        namespace = {"__name__": "isolated_server"}
        exec(compile(source, "server.py", "exec"), namespace)
        self.namespace = namespace
        self.resources = namespace["docker_resources"]
        self.app = namespace["authenticated_app"]

    def client(self, local="", hermes=""):
        with patch.dict(os.environ, MCP_LOCAL_TOKEN=local, HERMES_MCP_TOKEN=hermes):
            return TestClient(self.app(), headers={"Accept": "application/json, text/event-stream"})

    def test_both_clients(self):
        with self.client(CHATGPT, HERMES) as client:
            for headers in (LOCAL, BEARER):
                def rpc(method, params):
                    response = client.post("/mcp", headers=headers, json={
                        "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()["result"]

                info = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                          "clientInfo": {"name": "test", "version": "1"}})
                self.assertEqual(info["serverInfo"]["name"], "yumas-llm-plugin-mcp")
                tools = {t["name"]: t for t in rpc("tools/list", {})["tools"]}
                self.assertTrue(tools["get_docker_stats"]["annotations"]["readOnlyHint"])
                with patch.dict(self.resources.__globals__, docker_resources=lambda: {"containers": []}):
                    result = rpc("tools/call", {"name": "get_docker_stats", "arguments": {}})
                    self.assertFalse(result["isError"])
                self.assertIn("get_system_info", [t["name"] for t in rpc("tools/list", {})["tools"]])
                self.assertFalse(rpc("tools/call", {"name": "get_system_info", "arguments": {}})["isError"])
            for headers in ({}, {**LOCAL, **BEARER}, {"Authorization": "Bearer " + CHATGPT},
                            {"X-Research-Token": HERMES}, {"Authorization": "Basic " + HERMES},
                            list(LOCAL.items()) * 2):
                self.assertEqual(client.post("/mcp", headers=headers).status_code, 401)

    def test_status_and_queue_over_mcp(self):
        with self.client(CHATGPT, HERMES) as client:
            def call(name, **arguments):
                response = client.post("/mcp", headers=LOCAL, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": arguments}})
                result = response.json()["result"]
                self.assertFalse(result["isError"], result)
                return json.loads(result["content"][0]["text"])
            self.assertIn("managed_jobs", call("get_resource_limits"))
            with patch.dict(self.resources.__globals__, loaded_models=lambda: {"models": []}):
                self.assertEqual(call("get_ollama_running_models")["models"], [])
            sha = "c"*40
            self.assertEqual(call("request_update", commit_sha=sha)["request"]["commit"], sha)
            self.assertEqual(call("get_update_status")["state"], "awaiting_host_updater")
            self.assertEqual(call("cancel_update_request")["state"], "no_pending_request")

    def test_archive_mcp_boundary(self):
        ns = self.namespace
        ns["archives"] = ns["ArchiveQueue"](ns["ROOT"], ns["STATE"], "c"*64)
        (ns["ROOT"] / "example.txt").write_text("test")
        pull = {"Authorization": "Bearer " + "c"*64}
        with self.client(CHATGPT, HERMES) as client:
            self.assertEqual(client.get("/archive/pending", headers=BEARER).status_code, 401)
            self.assertEqual(client.post("/mcp", headers=pull).status_code, 401)
            def call(name, args, headers):
                response = client.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": args}})
                result = response.json()["result"]
                self.assertFalse(result["isError"], result)
                return result["content"][0]["text"]
            self.assertIn("queued", call("archive_to_unraid", {"filename":"example.txt","chat_title":"Hermes Setup Title"}, LOCAL))
            self.assertEqual(client.get("/archive/pending", headers=pull).json(), [])
            item, = client.get("/archive/pending", headers={**pull,"X-Archive-Layout":"chat-v1"}).json()
            self.assertEqual(item["folder"], "Hermes-Setup-Title")
            self.assertIn("queued", call("get_archive_status", {"archive_id":item["id"]}, BEARER))

    def test_cache(self):
        CID = "a" * 64
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, labels = root/'snapshot', root/'labels'
            read = self.resources
            with self.assertRaises(RuntimeError):
                read(cache, labels)
            cache.write_text(json.dumps(dict(sampled_at=0, containers=[])))
            with self.assertRaises(RuntimeError):
                read(cache, labels)
            cache.write_text(json.dumps(dict(sampled_at=time.time(), containers=[dict(id=CID, name='app')])))
            self.assertIsNone(read(cache, labels)['containers'][0]['vram_mib'])
            task = root/'123'
            task.mkdir()
            (task/'comm').write_text('runner')
            for group in ['/docker/'+CID, '/system.slice/docker-'+CID+'.scope']:
                (task/'cgroup').write_text('0::'+group+'\n')
                tasks = collect('GPU-1, 123, 40\nGPU-2, 123, 65', root)
                labels.write_text(json.dumps([time.time(), tasks]))
                self.assertEqual(read(cache, labels)['containers'][0]['vram_mib'], 105)
                labels.write_text(json.dumps([0, tasks]))
                self.assertIsNone(read(cache, labels)['containers'][0]['vram_mib'])

    def test_chatgpt_only(self):
        with self.client(local=CHATGPT) as client:
            self.assertEqual(client.post("/mcp", headers=BEARER).status_code, 401)
            self.assertEqual(client.post("/mcp").status_code, 401)

    def test_hermes_only(self):
        with self.client(hermes=HERMES) as client:
            self.assertEqual(client.post("/mcp", headers=LOCAL).status_code, 401)
            self.assertEqual(client.post("/mcp").status_code, 401)

    def test_invalid_credentials(self):
        for keys in (("", ""), (CHATGPT, CHATGPT), ("short", HERMES), ("", "short")):
            with self.assertRaises(RuntimeError):
                self.client(*keys)


class SupervisorTests(unittest.TestCase):
    def test_client_modes(self):
        import supervisor
        from unittest.mock import Mock

        for chatgpt, hermes in ((True, ""), (True, HERMES), (False, HERMES)):
            env = dict(RESEARCH_UID="1000", RESEARCH_GID="1000", MCP_LOCAL_TOKEN=CHATGPT,
                       HERMES_MCP_TOKEN=hermes)
            if chatgpt:
                env.update(CONTROL_PLANE_API_KEY="key", CONTROL_PLANE_TUNNEL_ID="id")
            else:
                env["CHATGPT_ENABLED"] = "false"
            with patch.dict(os.environ, env, clear=True), patch("supervisor.validate_collectors"), patch("supervisor.Path.mkdir"), \
                    patch("supervisor.os.chown"), patch("supervisor.signal.signal"), \
                    patch("supervisor.threading.Thread"), patch("supervisor.subprocess.Popen") as launch:
                launch.return_value.poll.return_value = 0
                supervisor.main(Mock())
                self.assertEqual(launch.call_count, 3 + int(chatgpt))
                server = launch.call_args_list[2].kwargs["env"]
                self.assertNotIn("CONTROL_PLANE_API_KEY", server)
                self.assertEqual(server["MCP_LOCAL_TOKEN"], CHATGPT if chatgpt else "")
                self.assertEqual(server["HERMES_MCP_TOKEN"], hermes)
                if chatgpt:
                    tunnel = launch.call_args_list[3].kwargs["env"]
                    self.assertNotIn("HERMES_MCP_TOKEN", tunnel)
                    self.assertEqual(tunnel["MCP_EXTRA_HEADERS"], "X-Research-Token: " + CHATGPT)
