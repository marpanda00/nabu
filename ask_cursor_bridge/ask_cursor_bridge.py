"""Ask Cursor bridge for the phone finder.

Polls Home Assistant for input_text.ask_cursor_query, runs a Cursor cloud
agent against the nabu git repo, then speaks a short answer on the phone finder.

Modes:
  - Home Assistant OS add-on: HA_URL + SUPERVISOR_TOKEN / HA_TOKEN + CURSOR_API_KEY
  - Windows/dev: reads cursor_key.key and talks to HA through the local ha-mcp URL
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent
KEY_CANDIDATES = [
    ROOT / "cursor_key.key",
    ROOT / "curser_key.key",
    pathlib.Path("/data/cursor_key.key"),
]
MCP_CFG = pathlib.Path(r"C:\Users\mario\.cursor\mcp.json")
OPTIONS_FILE = pathlib.Path("/data/options.json")
HA_QUERY = "input_text.ask_cursor_query"
HA_REPLY = "input_text.ask_cursor_reply"
HA_BUSY = "input_boolean.ask_cursor_busy"
SPEAKER = "media_player.phone_finder_speaker"
SATELLITE = "assist_satellite.phone_finder"
TTS = "tts.google_translate_en_com"
DEFAULT_REPO = "https://github.com/marpanda00/nabu"
MAX_SPEECH = 420
DEFAULT_PLAYBACK = "assist_satellite"
DEFAULT_SPEAKER_VOLUME = 0.85


def load_options() -> dict[str, Any]:
    if OPTIONS_FILE.is_file():
        try:
            return json.loads(OPTIONS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def load_api_key(options: dict[str, Any]) -> str:
    env = os.environ.get("CURSOR_API_KEY") or os.environ.get("GROK_BUILD_API_KEY")
    if env and env.strip():
        return env.strip()
    opt = str(options.get("cursor_api_key") or "").strip()
    if opt:
        return opt
    for path in KEY_CANDIDATES:
        if path.is_file() and path.stat().st_size > 0:
            return path.read_text(encoding="utf-8").strip()
    raise SystemExit("missing Cursor API key (env, options, or cursor_key.key)")


def repo_url(options: dict[str, Any]) -> str:
    return (
        os.environ.get("ASK_CURSOR_REPO")
        or str(options.get("repo_url") or "")
        or DEFAULT_REPO
    ).strip()


def poll_seconds(options: dict[str, Any]) -> float:
    try:
        return float(os.environ.get("ASK_CURSOR_POLL_S") or options.get("poll_seconds") or 2)
    except Exception:
        return 2.0


def playback_settings(options: dict[str, Any]) -> dict[str, Any]:
    mode = (
        os.environ.get("ASK_CURSOR_PLAYBACK")
        or str(options.get("playback") or "")
        or DEFAULT_PLAYBACK
    ).strip()
    try:
        volume = float(
            os.environ.get("ASK_CURSOR_SPEAKER_VOLUME")
            or options.get("speaker_volume")
            or DEFAULT_SPEAKER_VOLUME
        )
    except Exception:
        volume = DEFAULT_SPEAKER_VOLUME
    volume = min(max(volume, 0.0), 1.0)
    preannounce = options.get("announce_preannounce")
    if os.environ.get("ASK_CURSOR_PREANNOUNCE") is not None:
        preannounce = os.environ.get("ASK_CURSOR_PREANNOUNCE", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    return {
        "mode": mode,
        "speaker": (
            os.environ.get("ASK_CURSOR_SPEAKER")
            or str(options.get("speaker_entity") or "")
            or SPEAKER
        ).strip(),
        "satellite": (
            os.environ.get("ASK_CURSOR_SATELLITE")
            or str(options.get("assist_satellite_entity") or "")
            or SATELLITE
        ).strip(),
        "tts": (
            os.environ.get("ASK_CURSOR_TTS")
            or str(options.get("tts_entity") or "")
            or TTS
        ).strip(),
        "volume": volume,
        "preannounce": bool(preannounce) if preannounce is not None else False,
    }


def speak_answer(ha: Any, spoken: str, options: dict[str, Any]) -> str | None:
    """Play the answer on the phone finder. Returns an error string on failure."""
    pb = playback_settings(options)
    try:
        if pb["mode"] == "assist_satellite":
            ha.call_service(
                "assist_satellite",
                "announce",
                pb["satellite"],
                {"message": spoken, "preannounce": pb["preannounce"]},
            )
            return None
        ha.call_service(
            "media_player",
            "volume_set",
            pb["speaker"],
            {"volume_level": pb["volume"]},
        )
        try:
            ha.call_service("media_player", "media_unmute", pb["speaker"], {})
        except Exception:
            pass
        ha.call_service(
            "tts",
            "speak",
            pb["tts"],
            {
                "media_player_entity_id": pb["speaker"],
                "message": spoken,
            },
        )
        return None
    except Exception as exc:
        return f"Playback failed ({pb['mode']}): {type(exc).__name__}: {exc}"


def strip_prefix(sentence: str) -> str:
    text = sentence.strip()
    low = text.lower()
    for prefix in ("ask cursor ", "ask cursor"):
        if low.startswith(prefix):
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


class HaRest:
    """Home Assistant Core REST API (add-on / token)."""

    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body else {}

    def state(self, entity_id: str) -> str:
        try:
            row = self._request("GET", f"/api/states/{entity_id}")
            return str(row.get("state") or "")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return ""
            raise

    def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str | list[str] | None = None,
        data: dict | None = None,
    ) -> Any:
        body = dict(data or {})
        if entity_id is not None:
            body["entity_id"] = entity_id
        return self._request("POST", f"/api/services/{domain}/{service}", body)


class HaMcp:
    """Fallback HA access via the local Cursor ha-mcp endpoint."""

    def __init__(self) -> None:
        cfg = json.loads(MCP_CFG.read_text(encoding="utf-8"))
        self.url = cfg["mcpServers"]["ha-mcp"]["url"].replace(
            "http://192.168.12.169:9584",
            "http://[fe80::c33f:b1d7:a515:37f2%2521]:9584",
        )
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
                    "clientInfo": {"name": "ask-cursor-bridge", "version": "2"},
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

    def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str | list[str] | None = None,
        data: dict | None = None,
    ) -> Any:
        args: dict[str, Any] = {"domain": domain, "service": service}
        if entity_id is not None:
            args["entity_id"] = entity_id
        if data:
            args["data"] = data
        return self.call("ha_call_service", args)


def make_ha_client() -> Any:
    token = (
        os.environ.get("SUPERVISOR_TOKEN")
        or os.environ.get("HASSIO_TOKEN")
        or os.environ.get("HA_TOKEN")
        or ""
    ).strip()
    if token:
        base = (
            os.environ.get("HA_URL")
            or "http://supervisor/core"
        ).rstrip("/")
        return HaRest(base, token)
    if MCP_CFG.is_file():
        return HaMcp()
    raise SystemExit("No Home Assistant credentials found")


def run_cursor(prompt: str, api_key: str, repository: str) -> str:
    # Windows needs a pipe-discovery workaround for the local SDK bridge client.
    if sys.platform == "win32":
        os.environ.pop("CURSOR_SDK_BRIDGE_BIN", None)
        os.environ.pop("CURSOR_SDK_USE_REMOTE_BRIDGE", None)
        import win_bridge_patch

        win_bridge_patch.apply()

    from cursor_sdk import Agent, AgentOptions, Client, CloudAgentOptions, CloudRepository

    instruction = (
        "You are answering a spoken request from a Home Assistant voice satellite. "
        "Use the nabu repository if files are relevant. Keep the final answer under "
        "60 words, plain speech, no markdown, no code fences, no bullet lists.\n\n"
        f"Request: {prompt}"
    )
    options = AgentOptions(
        api_key=api_key,
        model="composer-2.5",
        cloud=CloudAgentOptions(
            repos=[CloudRepository(url=repository)],
            auto_create_pr=False,
            skip_reviewer_request=True,
        ),
    )
    with Client.launch_bridge(workspace=str(ROOT)) as client:
        result = Agent.prompt(instruction, options, client=client)
    status = getattr(result, "status", None)
    answer = getattr(result, "result", None) or ""
    if status and str(status).lower() not in ("finished", "success", "completed", "ok"):
        return f"Cursor finished with status {status}. {answer}".strip()
    return str(answer).strip() or "Cursor returned an empty answer."


def main() -> None:
    options = load_options()
    api_key = load_api_key(options)
    repository = repo_url(options)
    delay = poll_seconds(options)
    ha = make_ha_client()
    last = ""
    print(f"ask-cursor bridge ready repo={repository}", flush=True)
    while True:
        try:
            raw = ha.state(HA_QUERY)
            if not raw or raw in ("unknown", "unavailable", "", last):
                time.sleep(delay)
                continue
            question = strip_prefix(raw)
            if not question:
                last = raw
                ha.call_service("input_text", "set_value", HA_QUERY, {"value": ""})
                time.sleep(delay)
                continue
            print(f"question: {question[:120]}", flush=True)
            last = raw
            ha.call_service("input_boolean", "turn_on", HA_BUSY)
            try:
                answer = run_cursor(question, api_key, repository)
            except Exception as exc:
                answer = f"Cursor failed: {type(exc).__name__}"
                traceback.print_exc()
            spoken = speakable(answer)
            print(f"answer: {spoken[:160]}", flush=True)
            ha.call_service("input_text", "set_value", HA_REPLY, {"value": spoken[:255]})
            play_err = speak_answer(ha, spoken, options)
            if play_err:
                print(play_err, flush=True)
                ha.call_service(
                    "input_text",
                    "set_value",
                    HA_REPLY,
                    {"value": play_err[:255]},
                )
            ha.call_service("input_text", "set_value", HA_QUERY, {"value": ""})
            ha.call_service("input_boolean", "turn_off", HA_BUSY)
        except Exception:
            traceback.print_exc()
            try:
                ha = make_ha_client()
            except Exception:
                pass
            time.sleep(delay)


if __name__ == "__main__":
    main()
