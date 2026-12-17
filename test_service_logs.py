"""Tests for persistent bounded service logs."""
import asyncio
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from service_logs import ServiceLogs, read_service_logs, MAX_LINE_BYTES


class ServiceLogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.writer = ServiceLogs(self.directory,
                                  secrets=("local-token-123", 'api-key="456"'),
                                  max_bytes=512, echo=False)
        self.addCleanup(self.writer.close)

    def read(self, component="mcp", lines=100, max_bytes=65536):
        return read_service_logs(component, lines, max_bytes, directory=self.directory)

    def test_capture_and_redact(self):
        p = subprocess.Popen(
            [sys.executable, "-u", "-c",
             "import sys; print('stdout local-token-123'); "
             "print('stderr api-key=\\\"456\\\"', file=sys.stderr)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        reader = threading.Thread(target=self.writer.capture, args=("mcp", p.stdout))
        reader.start()
        self.assertEqual(p.wait(timeout=5), 0)
        reader.join(timeout=5)
        self.assertFalse(reader.is_alive())
        body = self.read()["log_tail"]
        self.assertIn("stdout [REDACTED]", body)
        self.assertIn("stderr [REDACTED]", body)
        self.assertNotIn("local-token-123", body)
        self.assertNotIn("api-key", body)

    def test_rotation_and_limit(self):
        for i in range(30):
            self.writer.write("tunnel", f"line {i:02}")
        self.assertTrue((self.directory / "tunnel.log.1").is_file())
        self.assertLessEqual(len(list(self.directory.glob("tunnel.log*"))), 3)
        log = self.read("tunnel", lines=4)
        self.assertEqual(log["lines_returned"], 4)
        self.assertTrue(log["truncated"])
        for i in range(26, 30):
            self.assertIn(f"line {i:02}", log["log_tail"])
        self.assertNotIn("line 25", log["log_tail"])
        log = self.read("tunnel", max_bytes=12)
        self.assertLessEqual(len(log["log_tail"].encode()), 12)
        self.assertTrue(log["truncated"])
        # Data persists when a supervisor reopens its log files.
        self.writer.close()
        other = ServiceLogs(self.directory, max_bytes=512, echo=False)
        try:
            self.assertIn("line 29", self.read("tunnel")["log_tail"])
            other.write("tunnel", "new supervisor")
            self.assertIn("new supervisor", self.read("tunnel")["log_tail"])
        finally:
            other.close()

    def test_redaction_limits_and_paths(self):
        raw = b"x" * MAX_LINE_BYTES + b"local-token-123\nlast\n"
        self.writer.capture("supervisor", io.BytesIO(raw))
        tail = self.read("supervisor")["log_tail"]
        self.assertIn("[oversized log line omitted]", tail)
        self.assertIn("last", tail)
        self.assertNotIn("local-token-123", tail)
        with self.assertRaises(ValueError):
            self.read("../state/jobs.sqlite3")
        with tempfile.TemporaryDirectory() as empty:
            self.assertFalse(read_service_logs(directory=empty)["available"])
        self.assertEqual((self.directory / "mcp.log").stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()
