"""Single-container process boundaries and failure handling."""
import os
from pathlib import Path
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import supervisor


class EmbeddedTests(unittest.TestCase):
    def setUp(self):
        env = dict(RESEARCH_UID="1000", RESEARCH_GID="1000",
                   CONTROL_PLANE_API_KEY="secret", CONTROL_PLANE_TUNNEL_ID="id",
                   MCP_LOCAL_TOKEN="a"*64, HERMES_MCP_TOKEN="b"*64, UNRAID_PULL_TOKEN="c"*64)
        self.start_patch(patch.dict(os.environ, env, clear=True))
        self.dirs = {"/opt/docker-private": (0, 0, 0o700),
                     "/opt/gpu-private": (0, 65532, 0o710),
                     "/gpu-labels": (65532, 65532, 0o755),
                     "/docker-stats": (0, 0, 0o755)}

        def info(path):
            uid, gid, mode = self.dirs[str(path)]
            return SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=stat.S_IFDIR | mode)

        self.start_patch(patch.object(Path, "lstat", info))
        for key in ("Path.mkdir", "os.chown", "signal.signal", "threading.Thread"):
            self.start_patch(patch("supervisor." + key))
        self.launch = self.start_patch(patch("supervisor.subprocess.Popen"))
        self.launch.return_value.poll.return_value = 0

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_collectors_have_minimal_environment(self):
        supervisor.main(Mock())
        calls = self.launch.call_args_list
        self.assertEqual([c.kwargs["user"] for c in calls], [0, 65532, 1000, 65534])
        for call in calls[:2]:
            self.assertEqual(call.kwargs["env"], {})
            self.assertEqual(call.kwargs["extra_groups"], [])

    def test_private_directories_and_reserved_ids(self):
        for name in ("RESEARCH_UID", "RESEARCH_GID"):
            with patch.dict(os.environ, {name: "65532"}), self.assertRaises(RuntimeError):
                supervisor.main(Mock())
        for path, (uid, gid, mode) in self.dirs.items():
            with patch.dict(self.dirs, {path: (uid, gid, mode | 0o007)}):
                with self.assertRaises(RuntimeError):
                    supervisor.main(Mock())
        self.launch.assert_not_called()

    def test_collector_failure_keeps_clients_alive(self):
        procs = [Mock() for i in range(4)]
        for child in procs:
            child.poll.return_value = 1
        for child in procs[2:]:
            child.poll.side_effect = [None, 0, 0, 0]
        self.launch.side_effect = procs
        with patch("supervisor.time.sleep") as sleep:
            supervisor.main(Mock())
            sleep.assert_called_once_with(0.5)

    def test_restart_only_failed_collector(self):
        logs = Mock()
        children = [Mock() for _ in range(5)]
        self.launch.side_effect = children
        for p in children:
            p.poll.return_value = 0
        for p in children[1:4]:
            p.poll.side_effect = [None, None, 0, 0]
        now = [0]
        def advance(sec):
            now[0] += sec
        with patch("supervisor.time.sleep", side_effect=advance), patch(
                "supervisor.time.monotonic", side_effect=lambda: now[0]):
            supervisor.main(logs)
        calls = self.launch.call_args_list
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0].args, calls[-1].args)
        self.assertEqual(now[0], 1)
