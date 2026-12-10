"""Windows-safe monkeypatch for cursor_sdk bridge discovery.

Python's selectors module cannot wait on pipe fds on Windows
(WinError 10038). The SDK bridge prints discovery on stderr; we drain
it from a helper thread instead.
"""
from __future__ import annotations

import os
import queue
import threading
import time
from collections.abc import Mapping
from typing import Any

from cursor_sdk._bridge import StderrLines, parse_discovery_line
from cursor_sdk.errors import CursorSDKError


def _read_discovery_windows(process, timeout: float, lines: StderrLines | None = None) -> Mapping[str, Any]:
    if process.stderr is None:
        raise CursorSDKError("Bridge process stderr is unavailable")
    buffered = lines if lines is not None else StderrLines()
    out: queue.Queue[tuple[str, Any]] = queue.Queue()
    stop = threading.Event()

    def worker() -> None:
        stderr_lines: list[str] = []
        try:
            while not stop.is_set():
                chunk = process.stderr.read(1)
                if not chunk:
                    last = buffered.finish()
                    if last is not None:
                        stderr_lines.append(last)
                        discovery = parse_discovery_line(last)
                        if discovery is not None:
                            out.put(("ok", discovery))
                            return
                    exit_code = process.poll()
                    if exit_code is not None:
                        out.put(
                            (
                                "err",
                                CursorSDKError(
                                    f"Bridge exited before discovery with status {exit_code}: "
                                    + "".join(stderr_lines)
                                    + (last or "")
                                ),
                            )
                        )
                        return
                    time.sleep(0.05)
                    continue
                buffered.feed(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
                while (line := buffered.pop_line()) is not None:
                    stderr_lines.append(line)
                    discovery = parse_discovery_line(line)
                    if discovery is not None:
                        out.put(("ok", discovery))
                        return
        except Exception as exc:  # noqa: BLE001
            out.put(("err", exc))

    # Prefer binary-ish reads: reopen isn't available; use text mode carefully.
    # The SDK opens stderr as text; feed expects bytes. Encode lines from text.
    def worker_text() -> None:
        stderr_lines: list[str] = []
        try:
            while not stop.is_set():
                line = process.stderr.readline()
                if not line:
                    exit_code = process.poll()
                    if exit_code is not None:
                        out.put(
                            (
                                "err",
                                CursorSDKError(
                                    f"Bridge exited before discovery with status {exit_code}: "
                                    + "".join(stderr_lines)
                                ),
                            )
                        )
                        return
                    time.sleep(0.05)
                    continue
                text = line.rstrip("\r\n")
                stderr_lines.append(text)
                discovery = parse_discovery_line(text)
                if discovery is not None:
                    out.put(("ok", discovery))
                    return
        except Exception as exc:  # noqa: BLE001
            out.put(("err", exc))

    thread = threading.Thread(target=worker_text, name="cursor-bridge-discovery", daemon=True)
    thread.start()
    try:
        kind, payload = out.get(timeout=timeout)
    except queue.Empty as error:
        stop.set()
        raise CursorSDKError("Timed out waiting for bridge discovery") from error
    stop.set()
    if kind == "err":
        raise payload
    return payload


def apply() -> None:
    import cursor_sdk._bridge as bridge

    bridge._read_discovery = _read_discovery_windows  # type: ignore[attr-defined]
