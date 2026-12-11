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
DIAG_TRIGGERS = frozenset(
    {
        "run diagnostics",
        "run diagnostic",
        "run self test",
        "self test",
        "run cursor diagnostics",
        "cursor diagnostics",
    }
)
NOTIFY_ID = "ask_cursor_diagnostics"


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


def is_diagnostics_request(question: str) -> bool:
    low = question.strip().lower().strip(" .?!")
    return low in DIAG_TRIGGERS or low.startswith("run diagn")


def post_ha_notification(ha: Any, title: str, message: str) -> None:
    try:
        ha.call_service(
            "persistent_notification",
            "create",
            None,
            {
                "title": title,
                "message": message,
                "notification_id": NOTIFY_ID,
            },
        )
    except Exception as exc:
        print(f"notification failed: {exc}", flush=True)


def format_state_line(ha: Any, entity_id: str) -> str:
    row = state_row(ha, entity_id)
    if not row:
        return f"- {entity_id}: not found"
    state = row.get("state")
    attrs = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    extra = []
    for key in (
        "friendly_name",
        "volume_level",
        "is_volume_muted",
        "device_class",
        "supported_features",
    ):
        if key in attrs:
            extra.append(f"{key}={attrs[key]!r}")
    suffix = f" ({', '.join(extra)})" if extra else ""
    return f"- {entity_id}: state={state!r}{suffix}"


def discover_phone_finder_entities(ha: Any) -> list[str]:
    if not hasattr(ha, "list_states"):
        return []
    found: list[str] = []
    for row in ha.list_states():
        eid = str(row.get("entity_id") or "")
        low = eid.lower()
        if "phone_finder" in low or "phonefinder" in low:
            found.append(eid)
    return sorted(found)


def state_row(ha: Any, entity_id: str) -> dict[str, Any] | None:
    if hasattr(ha, "state_row"):
        return ha.state_row(entity_id)
    state = ha.state(entity_id)
    if not state:
        return None
    return {"entity_id": entity_id, "state": state, "attributes": {}}


def run_diagnostics(ha: Any, options: dict[str, Any]) -> tuple[str, str]:
    """Check entities, run announce tests, return (spoken_summary, full_report)."""
    pb = playback_settings(options)
    lines = [
        "Ask Cursor bridge diagnostics",
        "",
        "Configured playback:",
        f"- mode: {pb['mode']}",
        f"- assist_satellite: {pb['satellite']}",
        f"- media_player: {pb['speaker']}",
        f"- tts: {pb['tts']}",
        f"- speaker_volume: {pb['volume']}",
        f"- preannounce: {pb['preannounce']}",
        "",
        "Entity states:",
    ]
    for eid in (pb["satellite"], pb["speaker"], pb["tts"]):
        lines.append(format_state_line(ha, eid))

    related = discover_phone_finder_entities(ha)
    if related:
        lines.extend(["", "Entities matching phone finder:", *[f"- {e}" for e in related]])

    satellite = pb["satellite"]
    if not state_row(ha, satellite) and related:
        candidates = [e for e in related if e.startswith("assist_satellite.")]
        if len(candidates) == 1:
            satellite = candidates[0]
            lines.append(
                f"\nUsing discovered satellite {satellite} for announce tests "
                f"(update add-on assist_satellite_entity)."
            )

    lines.extend(["", "Playback tests (watch the phone during the next 15 seconds):"])
    tests = [
        ("TTS without chime", False, "Ask Cursor diagnostic. Can you hear this sentence?"),
        ("chime only check", True, "Chime test."),
    ]
    failures = 0
    for label, preannounce, message in tests:
        try:
            ha.call_service(
                "assist_satellite",
                "announce",
                satellite,
                {"message": message, "preannounce": preannounce},
            )
            lines.append(f"- {label}: Home Assistant accepted the command")
        except Exception as exc:
            failures += 1
            lines.append(f"- {label}: FAILED {type(exc).__name__}: {exc}")
        time.sleep(5)

    speaker = pb["speaker"]
    sp = state_row(ha, speaker)
    if sp and isinstance(sp.get("attributes"), dict):
        attrs = sp["attributes"]
        if attrs.get("is_volume_muted"):
            lines.append(f"- {speaker} was muted; trying to unmute.")
            try:
                ha.call_service("media_player", "media_unmute", speaker, {})
            except Exception as exc:
                lines.append(f"- unmute failed: {exc}")
        try:
            ha.call_service(
                "media_player",
                "volume_set",
                speaker,
                {"volume_level": pb["volume"]},
            )
            lines.append(f"- set {speaker} volume to {pb['volume']}")
        except Exception as exc:
            lines.append(f"- volume_set failed: {exc}")

    lines.extend(
        [
            "",
            "What your symptoms usually mean:",
            "- Screen shows Speaking plus end click but no voice: the Assist pipeline",
            "  TTS audio is silent, or the phone media volume is at zero. Turn volume up",
            "  on the phone while it says Speaking.",
            "- If the chime test is audible but the sentence is not: change Text-to-speech",
            "  under Settings → Voice assistants for this device.",
            "- If neither test is audible: wrong satellite entity or the phone cannot",
            "  reach Home Assistant to download speech audio.",
            "",
            "Add-on log has the same report. Re-run anytime: say "
            '"ask cursor run diagnostics".',
        ]
    )
    full = "\n".join(lines)
    if failures:
        spoken = (
            "Diagnostics finished with errors. Open the Home Assistant app, "
            "tap the bell icon, and read Ask Cursor diagnostics."
        )
    else:
        spoken = (
            "Diagnostics finished. I ran two speech tests on the phone finder. "
            "Open the Home Assistant app and tap the bell for the full report."
        )
    post_ha_notification(ha, "Ask Cursor diagnostics", full)
    print(full, flush=True)
    return spoken, full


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
        row = self.state_row(entity_id)
        return str(row.get("state") or "") if row else ""

    def state_row(self, entity_id: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", f"/api/states/{entity_id}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def list_states(self) -> list[dict[str, Any]]:
        rows = self._request("GET", "/api/states")
        return rows if isinstance(rows, list) else []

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
        row = self.state_row(entity_id)
        return str(row.get("state") or "") if row else ""

    def state_row(self, entity_id: str) -> dict[str, Any] | None:
        payload = self.call("ha_get_state", {"entity_id": entity_id})
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict) and "state" in data:
            return {
                "entity_id": entity_id,
                "state": data.get("state"),
                "attributes": data.get("attributes") or {},
            }
        states = data.get("states") if isinstance(data, dict) else None
        if isinstance(states, dict) and entity_id in states:
            row = states[entity_id]
            return {
                "entity_id": entity_id,
                "state": row.get("state"),
                "attributes": row.get("attributes") or {},
            }
        return None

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
                if is_diagnostics_request(question):
                    spoken, _report = run_diagnostics(ha, options)
                    ha.call_service(
                        "input_text",
                        "set_value",
                        HA_REPLY,
                        {"value": "Diagnostics finished. See bell notification."[:255]},
                    )
                    play_err = speak_answer(ha, spoken, options)
                    if play_err:
                        print(play_err, flush=True)
                    ha.call_service("input_text", "set_value", HA_QUERY, {"value": ""})
                    ha.call_service("input_boolean", "turn_off", HA_BUSY)
                    continue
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
