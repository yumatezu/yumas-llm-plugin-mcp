"""Bounded, per-component service logs shared by the supervisor and MCP."""
import json
import logging
import os
import re
import stat
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, quote_plus

LOG_DIR = Path("/var/log/research")
COMPONENTS = ("mcp", "supervisor", "gpu-labels", "docker-stats",
              "chatgpt", "tunnel", "hermes", "claude", "claude-tunnel")
BACKUPS = 2
MAX_LINE_BYTES = 65536


class ReadableLogHandler(RotatingFileHandler):
    """Create root-owned readable files in the supervisor-controlled directory."""

    def _open(self):
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT |
                     os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Log is not a regular file")
            os.fchmod(fd, 0o644)
            return os.fdopen(fd, "a", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise


class ServiceLogs:
    def __init__(self, directory, secrets=(), max_bytes=1048576, echo=True, components=COMPONENTS):
        self.echo = echo
        self.handlers = {}
        variants = set()
        for secret in secrets:
            if secret:
                variants.update((secret, json.dumps(secret)[1:-1],
                                 quote(secret, safe=""), quote_plus(secret)))
        self.secrets = sorted(variants, key=len, reverse=True)
        self.directory = Path(directory)
        # Containers share this directory. Each opens only the files it writes,
        # because two processes must not rotate the same file.
        for component in components:
            self.handlers[component] = ReadableLogHandler(
                self.directory / (component + ".log"), maxBytes=max_bytes,
                backupCount=BACKUPS, encoding="utf-8")

    def redact(self, message):
        for secret in self.secrets:
            message = message.replace(secret, "[REDACTED]")
        return message

    def write(self, component, message):
        if component not in self.handlers:
            raise ValueError("Unknown log component")
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        message = self.redact(str(message)).replace("\r", "\\r").replace("\n", "\\n")
        rendered = f"{stamp} [{component}] {message}"
        record = logging.LogRecord(component, logging.INFO, "", 0, rendered, (), None)
        handler = self.handlers[component]
        handler.handle(record)
        if self.echo:
            try:
                print(rendered, flush=True)
            except OSError:
                pass

    def capture(self, component, stream):
        # Limit individual lines and discard oversized lines in their entirety
        # so a credential split across chunks cannot escape literal redaction.
        try:
            while True:
                raw = stream.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(MAX_LINE_BYTES + 1)
                    self.write(component, "[oversized log line omitted]")
                    continue
                self.write(component, raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        finally:
            stream.close()

    def close(self):
        for handler in self.handlers.values():
            handler.close()


def read_service_logs(component="mcp", lines=100, max_bytes=65536, directory=LOG_DIR):
    """Read a bounded tail across rotations. No arbitrary path access."""
    if component not in COMPONENTS:
        raise ValueError("Unknown log component")
    lines = max(1, min(int(lines), 1000))
    limit = max(1, min(int(max_bytes), 262144))
    chunks = []
    remaining = limit
    truncated = False
    available = False
    for i in range(BACKUPS + 1):
        name = component + ".log" + (f".{i}" if i else "")
        source = Path(directory) / name
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Log is not a regular file")
            available = True
            if info.st_size > remaining:
                truncated = True
            if remaining:
                stream.seek(max(0, info.st_size - remaining))
                data = stream.read(remaining)
                chunks.append(data)
                remaining -= len(data)
    data = b"".join(reversed(chunks))
    tail = data.splitlines(keepends=True)
    if len(tail) > lines:
        truncated = True
    output = b"".join(tail[-lines:]).decode("utf-8", errors="replace")
    return {"component": component, "available": available,
            "truncated": truncated, "lines_returned": len(tail[-lines:]),
            "log_tail": output}
