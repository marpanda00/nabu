"""Ask Cursor bridge for the phone finder.

Polls Home Assistant for input_text.ask_cursor_query, runs a local Cursor
agent against C:\\Code\\nabu, then speaks a short answer on the phone finder.
"""
from __future__ import annotations

import json
import pathlib
import re
import time
import traceback
import urllib.request
from typing import Any

ROOT = pathlib.Path(r"C:\Code\nabu")
KEY_CANDIDATES = [ROOT / "cursor_key.key", ROOT / "curser_key.key"]
MCP_CFG = pathlib.Path(r"C:\Users\mario\.cursor\mcp.json")
HA_QUERY = "input_text.ask_cursor_query"
HA_REPLY = "input_text.ask_cursor_reply"
HA_BUSY = "input_boolean.ask_cursor_busy"
SPEAKER = "media_player.phone_finder_speaker"
TTS = "tts.google_translate_en_com"
POLL_S = 2.0
MAX_SPEECH = 420


def load_api_key() -> str:
    for path in KEY_CANDIDATES:
        if path.is_file() and path.stat().st_size > 0:
            return path.read_text(encoding="utf-8").strip()
    raise SystemExit(f"missing Cursor API key file in {ROOT}")


def mcp_url() -> str:
    cfg = json.loads(MCP_CFG.read_text(encoding="utf-8"))
    return cfg["mcpServers"]["ha-mcp"]["url"].replace(
        "http://192.168.12.169:9584",
        "http://[fe80::c33f:b1d7:a515:37f2%2521]:9584",
    )


class HaMcp:
    def __init__(self) -> None:
        self.url = mcp_url()
        self.session: str | None = None
        self._req_id = 0
        self._connect()

    def _post(self, payload: dict) -> tuple[str | None, Any]:
        data = json.dumps(payload).encode()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or self.session
            body = resp.read().decode("utf-8", "replace")
        chunks = [line[5:].strip() for line in body.splitlines() if line.startswith("data:")]
        text = "\n".join(chunks) if chunks else body
        return sid, json.loads(text)

    def _connect(self) -> None:
        sid, _ = self._post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "ask-cursor-bridge", "version": "1"},
                },
            }
        )
        self.session = sid
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            pass

    def call(self, name: str, arguments: dict) -> Any:
        self._req_id += 1
        try:
            _sid, payload = self._post(
                {
                    "jsonrpc": "2.0",
                    "id": self._req_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )
        except Exception:
            self._connect()
            _sid, payload = self._post(
                {
                    "jsonrpc": "2.0",
                    "id": self._req_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )
        result = payload.get("result", payload)
        if isinstance(result, dict) and result.get("content"):
            text = result["content"][0].get("text", "")
            try:
                return json.loads(text)
            except Exception:
                return {"raw": text}
        return result

    def state(self, entity_id: str) -> str:
        payload = self.call("ha_get_state", {"entity_id": entity_id})
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict) and "state" in data:
            return str(data.get("state") or "")
        states = data.get("states") if isinstance(data, dict) else None
        if isinstance(states, dict) and entity_id in states:
            return str(states[entity_id].get("state") or "")
        return ""

    def call_service(self, domain: str, service: str, entity_id: str | list[str] | None = None, data: dict | None = None) -> Any:
        args: dict[str, Any] = {"domain": domain, "service": service}
        if entity_id is not None:
            args["entity_id"] = entity_id
        if data:
            args["data"] = data
        return self.call("ha_call_service", args)


def strip_prefix(sentence: str) -> str:
    text = sentence.strip()
    low = text.lower()
    for prefix in ("ask cursor ", "ask cursor", "ask Cursor "):
        if low.startswith(prefix.lower()):
            return text[len(prefix) :].strip(" .?!")
    return text.strip(" .?!")


def speakable(text: str) -> str:
    cleaned = re.sub(r"[`*_#>+\[\]\(\)]", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= MAX_SPEECH:
        return cleaned
    cut = cleaned[: MAX_SPEECH - 20]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + ". That is the short version."


def run_cursor(prompt: str, api_key: str) -> str:
    import os
    import win_bridge_patch

    # Prefer the bundled Windows launcher; a PATH wrapper can hang.
    os.environ.pop("CURSOR_SDK_BRIDGE_BIN", None)
    os.environ.pop("CURSOR_SDK_USE_REMOTE_BRIDGE", None)
    win_bridge_patch.apply()
    from cursor_sdk import Agent, AgentOptions, LocalAgentOptions

    instruction = (
        "You are answering a spoken request from a Home Assistant voice satellite. "
        "Work in this folder if files are relevant. Keep the final answer under 60 words, "
        "plain speech, no markdown, no code fences, no bullet lists.\n\n"
        f"Request: {prompt}"
    )
    result = Agent.prompt(
        instruction,
        AgentOptions(
            api_key=api_key,
            model="composer-2.5",
            local=LocalAgentOptions(cwd=str(ROOT)),
        ),
    )
    status = getattr(result, "status", None)
    answer = getattr(result, "result", None) or ""
    if status and str(status).lower() not in ("finished", "success", "completed", "ok"):
        return f"Cursor finished with status {status}. {answer}".strip()
    return str(answer).strip() or "Cursor returned an empty answer."


def main() -> None:
    api_key = load_api_key()
    ha = HaMcp()
    last = ""
    print("ask-cursor bridge ready", flush=True)
    while True:
        try:
            raw = ha.state(HA_QUERY)
            if not raw or raw in ("unknown", "unavailable", "", last):
                time.sleep(POLL_S)
                continue
            question = strip_prefix(raw)
            if not question:
                last = raw
                ha.call_service("input_text", "set_value", HA_QUERY, {"value": ""})
                time.sleep(POLL_S)
                continue
            print(f"question: {question[:120]}", flush=True)
            last = raw
            ha.call_service("input_boolean", "turn_on", HA_BUSY)
            try:
                answer = run_cursor(question, api_key)
            except Exception as exc:
                answer = f"Cursor failed: {type(exc).__name__}"
                traceback.print_exc()
            spoken = speakable(answer)
            print(f"answer: {spoken[:160]}", flush=True)
            ha.call_service("input_text", "set_value", HA_REPLY, {"value": spoken[:255]})
            ha.call_service(
                "tts",
                "speak",
                TTS,
                {
                    "media_player_entity_id": SPEAKER,
                    "message": spoken,
                },
            )
            ha.call_service("input_text", "set_value", HA_QUERY, {"value": ""})
            ha.call_service("input_boolean", "turn_off", HA_BUSY)
        except Exception:
            traceback.print_exc()
            try:
                ha = HaMcp()
            except Exception:
                pass
            time.sleep(POLL_S)


if __name__ == "__main__":
    main()
