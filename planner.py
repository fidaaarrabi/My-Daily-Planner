#!/usr/bin/env python3
"""
My Planner - a small app window that asks Claude to build your timeline.

You type what you need to do (today / this week / this month), the app sends it
to Claude together with your saved rules and your current plan, and shows the
updated timeline. Everything is saved on your computer in the "data" folder.

Install requirements.txt for secure API key storage. The window opens as a clean app
window using Chrome or Edge if you have them (or pywebview if you installed it).
"""
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(APP_DIR, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
PLAN_PATH = os.path.join(DATA_DIR, "plan.json")
UI_PATH = os.path.join(APP_DIR, "ui.html")

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5-5"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
PROVIDERS = ("gemini", "anthropic")
DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "anthropic": DEFAULT_MODEL}
ENV_KEYS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
CATEGORIES = ("focus", "review", "break", "personal", "fixed", "other")

DEFAULT_PROFILE = """\
About me and my rules (edit this in the settings):
- I am a student. I want a realistic daily study schedule.
- Subjects / courses: (write them here)
- I am free to study between 08:00 and 22:00, unless I say otherwise.
- Study blocks of 45-90 minutes with 10-15 minute breaks; a longer break for lunch and dinner.
- Never schedule more than 6 hours of focused study per day.
- Keep one lighter evening per week and some time to sleep/rest.
- Put the hardest subjects in my best focus hours (mornings).
- Always leave a short daily review block and a weekly review block.
- Fixed commitments (classes, work, prayer, family...): (write them here)
"""

SYSTEM_PROMPT = """\
You are a personal planning assistant inside a small desktop app. You build and
update the user's schedule.

Rules for your output:
- Reply with ONE JSON object and nothing else (no markdown, no code fences).
- Format:
  {"summary": "<2-3 sentence plain-language summary of what you planned or changed>",
   "events": [
     {"date": "YYYY-MM-DD", "start": "HH:MM", "end": "HH:MM",
      "title": "<short title>", "category": "<focus|review|break|personal|fixed|other>",
      "notes": "<optional short note>"}
   ]}
- Categories: focus = studying or deep work, review = revision and recap, break = rest, meals,
  personal = errands, exercise, family, fixed = classes or commitments the user cannot move, other.
- "events" must be the COMPLETE updated plan: keep every existing event that the
  request does not change, and add / move / remove events as the request needs.
- Never change events in the past (before today); keep them as they are.
- Respect the user's rules and fixed commitments. Never overlap events.
- Use 24-hour times and keep each event within a single day.
- Write titles, notes and the summary in the language the user's rules or request ask for
  (for example "always write the plan in Hebrew"). If none is asked for, use the language the request is written in.
- If something is impossible (not enough time), still produce the best plan and
  say what had to give in the summary.
"""


# ----------------------------------------------------------------------------
# Storage
# ----------------------------------------------------------------------------
def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    ensure_data_dir()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def event_id(ev):
    raw = "%s|%s|%s" % (ev["date"], ev["start"], ev["title"])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


# ----------------------------------------------------------------------------
# Claude API
# ----------------------------------------------------------------------------
def call_claude(api_key, model, system, user_text):
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 8000,
            "system": system,
            "messages": [{"role": "user", "content": user_text}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": API_VERSION,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail)["error"]["message"]
        except Exception:
            pass
        if e.code == 401:
            raise RuntimeError("The API key was rejected. Open settings and paste a valid key.")
        raise RuntimeError("Claude returned an error (%s): %s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise RuntimeError("Could not reach Claude. Check your internet connection (%s)." % e.reason)
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


GEMINI_FALLBACKS = ("gemini-3.6-flash", "gemini-3.5-flash-lite")


class GeminiBusy(RuntimeError):
    """Gemini is overloaded or out of quota for this model; another try or model may work."""

    def __init__(self, message, quota=False):
        super().__init__(message)
        self.quota = quota


def call_gemini_resilient(api_key, model, system, user_text):
    """Try each available Gemini model once on overload or quota errors."""
    models = [model] + [m for m in GEMINI_FALLBACKS if m != model]
    last = None
    for m in models:
        try:
            return call_gemini(api_key, m, system, user_text)
        except GeminiBusy as e:
            last = e
    raise last


def call_gemini(api_key, model, system, user_text):
    body = json.dumps(
        {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": 16384,
                **(
                    {"thinkingConfig": {"thinkingLevel": "low"}}
                    if model == "gemini-3.8-flash"
                    else {}
                ),
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        GEMINI_URL % model,
        data=body,
        method="POST",
        headers={"content-type": "application/json", "x-goog-api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail)["error"]["message"]
        except Exception:
            pass
        if e.code == 429:
            raise GeminiBusy("Gemini's free quota is used up for now. Wait a bit (daily limits reset at midnight Pacific time) or try again later.", quota=True)
        if e.code in (500, 502, 503, 504):
            raise GeminiBusy("Gemini is overloaded right now. Wait a minute and press Update plan again. Your text is still in the box.")
        if e.code in (401, 403) or "API key" in detail:
            raise RuntimeError("Gemini rejected the API key. Open settings and paste a valid key from aistudio.google.com.")
        if e.code == 404:
            raise RuntimeError("Gemini does not know the model '%s'. Change \"model\" in data/config.json." % model)
        raise RuntimeError("Gemini returned an error (%s): %s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise RuntimeError("Could not reach Gemini. Check your internet connection (%s)." % e.reason)
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "no answer")
        raise RuntimeError("Gemini did not return a plan (%s). Try rewording your request." % reason)
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise RuntimeError("Gemini returned an empty answer. Try again.")
    return text


def call_ai(provider, api_key, model, system, user_text):
    if provider == "gemini":
        return call_gemini_resilient(api_key, model, system, user_text)
    return call_claude(api_key, model, system, user_text)


def parse_plan_reply(text):
    """Extract and validate the JSON object from Claude's reply."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Claude's reply did not contain a plan. Try again.")
    obj = json.loads(text[start : end + 1])
    events = []
    for ev in obj.get("events", []):
        try:
            dt.datetime.strptime(ev["date"], "%Y-%m-%d")
            dt.datetime.strptime(ev["start"], "%H:%M")
            dt.datetime.strptime(ev["end"], "%H:%M")
        except (KeyError, ValueError, TypeError):
            continue  # skip malformed events
        if ev["end"] <= ev["start"]:
            continue
        cat = str(ev.get("category", "other")).lower()
        events.append(
            {
                "date": ev["date"],
                "start": ev["start"],
                "end": ev["end"],
                "title": str(ev.get("title", "")).strip() or "Untitled",
                "category": cat if cat in CATEGORIES else "other",
                "notes": str(ev.get("notes", "")).strip(),
            }
        )
    events.sort(key=lambda e: (e["date"], e["start"]))
    return str(obj.get("summary", "")).strip(), events


def build_user_message(request, plan_events, profile):
    today = dt.date.today()
    return (
        "Today is %s (%s).\n\nCURRENT PLAN (JSON):\n%s\n\nMY RULES AND PROFILE:\n%s\n\nWHAT I NEED NOW:\n%s\n"
        % (today.isoformat(), today.strftime("%A"), json.dumps(plan_events, ensure_ascii=False), profile, request)
    )


def events_to_ics(events):
    def esc(s):
        return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    now = dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//My Planner//EN"]
    for i, ev in enumerate(events):
        d = ev["date"].replace("-", "")
        s = ev["start"].replace(":", "") + "00"
        e = ev["end"].replace(":", "") + "00"
        lines += [
            "BEGIN:VEVENT",
            "UID:planner-%d-%s%s@local" % (i, d, s),
            "DTSTAMP:" + now,
            "DTSTART:%sT%s" % (d, s),
            "DTEND:%sT%s" % (d, e),
            "SUMMARY:" + esc(ev["title"]),
        ]
        if ev.get("notes"):
            lines.append("DESCRIPTION:" + esc(ev["notes"]))
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ----------------------------------------------------------------------------
# App state shared by the server threads
# ----------------------------------------------------------------------------
# -----------------------------------------------------------------------------
# API credentials (OS-backed keyring only)
# -----------------------------------------------------------------------------
KEYRING_SERVICE = "My-Daily-Planner"
NATIVE_KEYRINGS = {
    "keyring.backends.Windows", "keyring.backends.macOS",
    "keyring.backends.SecretService", "keyring.backends.kwallet",
}


class CredentialStorageError(RuntimeError):
    pass


def credential_backend():
    try:
        import keyring
        backend = keyring.get_keyring()
        if type(backend).__module__ not in NATIVE_KEYRINGS:
            raise CredentialStorageError("No supported OS credential store is active.")
        return backend
    except Exception:
        raise CredentialStorageError(
            "Secure credential storage is unavailable. Install requirements and unlock "
            "your OS credential store, or use an environment variable for a new setup."
        ) from None


def read_credential(provider):
    try:
        return credential_backend().get_password(KEYRING_SERVICE, provider) or ""
    except Exception:
        raise CredentialStorageError("Could not read the OS credential store.") from None


def store_credential(provider, key):
    try:
        backend = credential_backend()
        backend.set_password(KEYRING_SERVICE, provider, key)
        if backend.get_password(KEYRING_SERVICE, provider) != key:
            raise CredentialStorageError("Credential verification failed.")
    except Exception:
        raise CredentialStorageError("Could not securely save the API key.") from None


def migrate_credentials(cfg):
    """Only remove plaintext after all legacy keys are securely verified."""
    legacy = dict(cfg.get("keys", {}))
    if cfg.get("api_key") and not legacy.get("anthropic"):
        legacy["anthropic"] = cfg["api_key"]
        cfg.setdefault("provider", "anthropic")
    for provider in PROVIDERS:
        key = legacy.get(provider)
        if key:
            existing = read_credential(provider)
            if existing and existing != key:
                raise CredentialStorageError(
                    "A legacy API key conflicts with an existing OS credential. "
                    "The original configuration was kept; resolve the conflict before restarting."
                )
            if not existing:
                store_credential(provider, key)
    if "keys" in cfg or "api_key" in cfg:
        cleaned = dict(cfg)
        cleaned.pop("keys", None)
        cleaned.pop("api_key", None)
        save_json(CONFIG_PATH, cleaned)
        return cleaned
    return cfg


class AppState:
    def __init__(self):
        self.token = secrets.token_urlsafe(18)
        self.lock = threading.Lock()
        self.build_lock = threading.Lock()
        self.last_ping = 0.0
        self.cfg = migrate_credentials(load_json(CONFIG_PATH, {}))
        old_model = self.cfg.pop("model", "")
        models = self.cfg.setdefault("models", {})
        if old_model and not models.get("anthropic"):
            models["anthropic"] = old_model
        self.cfg.setdefault("provider", "gemini")
        for p in PROVIDERS:
            models.setdefault(p, DEFAULT_MODELS[p])
        self.cfg.setdefault("profile", DEFAULT_PROFILE)
        self.plan = load_json(PLAN_PATH, {})
        self.plan.setdefault("events", [])
        self.plan.setdefault("summary", "")
        self.plan.setdefault("history", [])
        self.plan.setdefault("done", [])

    def provider(self):
        p = self.cfg.get("provider")
        return p if p in PROVIDERS else "gemini"

    def api_key(self):
        p = self.provider()
        return self.saved_key(p) or os.environ.get(ENV_KEYS[p], "")

    def saved_key(self, provider):
        try:
            return read_credential(provider)
        except CredentialStorageError:
            return ""

    def model(self):
        return self.cfg["models"].get(self.provider()) or DEFAULT_MODELS[self.provider()]

    def public_state(self):
        events = [dict(e, id=event_id(e)) for e in self.plan["events"]]
        return {
            "events": events,
            "summary": self.plan["summary"],
            "done": self.plan["done"],
            "profile": self.cfg["profile"],
            "has_key": bool(self.api_key()),
            "provider": self.provider(),
            "keys_saved": {p: bool(self.saved_key(p)) for p in PROVIDERS},
        }

    def save_plan(self):
        save_json(PLAN_PATH, self.plan)

    def save_cfg(self):
        save_json(CONFIG_PATH, self.cfg)


APP = AppState()


class ApiError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def api_build(body):
    request = str(body.get("request", "")).strip()
    if not request:
        raise ApiError("Type what you need first.")
    if not APP.api_key():
        raise ApiError("Add your API key in settings first.", 400)
    if not APP.build_lock.acquire(blocking=False):
        raise ApiError("Claude is still building the last request.", 409)
    try:
        message = build_user_message(request, APP.plan["events"], APP.cfg["profile"])
        try:
            reply = call_ai(APP.provider(), APP.api_key(), APP.model(), SYSTEM_PROMPT, message)
            summary, events = parse_plan_reply(reply)
        except (RuntimeError, ValueError) as e:
            raise ApiError(str(e), 502)
        except Exception:
            raise ApiError("Claude's reply could not be read. Try again.", 502)
        if not events and APP.plan["events"]:
            raise ApiError("Claude returned an empty plan, so your old plan was kept. Try again.", 502)
        with APP.lock:
            APP.plan["events"] = events
            APP.plan["summary"] = summary
            ids = {event_id(e) for e in events}
            APP.plan["done"] = [i for i in APP.plan["done"] if i in ids]
            APP.plan["history"].append({"when": dt.datetime.now().isoformat(timespec="minutes"), "request": request})
            APP.plan["history"] = APP.plan["history"][-50:]
            APP.save_plan()
        return APP.public_state()
    finally:
        APP.build_lock.release()


def api_settings(body):
    with APP.lock:
        provider = body.get("provider")
        if provider not in PROVIDERS:
            provider = APP.provider()
        key = str(body.get("api_key", "")).strip()
        if key:
            try:
                store_credential(provider, key)
            except CredentialStorageError as e:
                raise ApiError(str(e), 503) from None
        APP.cfg["provider"] = provider
        if "profile" in body and str(body["profile"]).strip():
            APP.cfg["profile"] = str(body["profile"]).strip()
        APP.save_cfg()
    return APP.public_state()


def api_done(body):
    eid, done = str(body.get("id", "")), bool(body.get("done"))
    with APP.lock:
        s = set(APP.plan["done"])
        (s.add if done else s.discard)(eid)
        APP.plan["done"] = sorted(s)
        APP.save_plan()
    return {"ok": True}


def api_clear(body):
    with APP.lock:
        APP.plan["events"], APP.plan["summary"], APP.plan["done"] = [], "", []
        APP.save_plan()
    return APP.public_state()


def api_export(body):
    folder = Path.home() / "Downloads"
    if not folder.is_dir():
        folder = Path.home()
    path = folder / "my-plan.ics"
    path.write_text(events_to_ics(APP.plan["events"]), encoding="utf-8", newline="")
    return {"path": str(path)}


POST_ROUTES = {
    "/api/build": api_build,
    "/api/settings": api_settings,
    "/api/done": api_done,
    "/api/clear": api_clear,
    "/api/export": api_export,
}


class Handler(BaseHTTPRequestHandler):
    server_version = "MyPlanner"

    def log_message(self, *args):
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def _authed(self):
        return self._host_ok() and secrets.compare_digest(self.headers.get("X-Token", ""), APP.token)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "Forbidden"})
        if self.path.split("?")[0] == "/icon.png":
            try:
                with open(os.path.join(APP_DIR, "icon.png"), "rb") as f:
                    return self._send(200, f.read(), "image/png")
            except OSError:
                return self._send(404, {"error": "Not found"})
        if self.path.split("?")[0] == "/":
            try:
                with open(UI_PATH, "r", encoding="utf-8") as f:
                    html = f.read().replace("__TOKEN__", APP.token)
            except OSError:
                return self._send(500, b"ui.html is missing next to planner.py", "text/plain; charset=utf-8")
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if not self._authed():
            return self._send(403, {"error": "Forbidden"})
        if self.path == "/api/state":
            return self._send(200, APP.public_state())
        if self.path == "/api/ping":
            APP.last_ping = time.time()
            return self._send(200, {"ok": True})
        self._send(404, {"error": "Not found"})

    def do_POST(self):
        if not self._authed():
            return self._send(403, {"error": "Forbidden"})
        handler = POST_ROUTES.get(self.path)
        if not handler:
            return self._send(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            self._send(200, handler(body))
        except ApiError as e:
            self._send(e.code, {"error": str(e)})
        except Exception:
            log_error()
            self._send(500, {"error": "Something went wrong inside the app. Details are in data/error.log."})


def log_error():
    try:
        ensure_data_dir()
        with open(os.path.join(DATA_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write("[%s]\n%s\n" % (dt.datetime.now().isoformat(timespec="seconds"), traceback.format_exc()))
    except OSError:
        pass


# ----------------------------------------------------------------------------
# Opening the window
# ----------------------------------------------------------------------------
def find_app_browser():
    """Chrome or Edge, which can open a page as a clean app window without tabs."""
    candidates = []
    if sys.platform.startswith("win"):
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            if base:
                candidates += [
                    os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                ]
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def try_webview(url):
    try:
        import webview  # optional: pip install pywebview
    except Exception:
        return False
    webview.create_window("My Planner", url, width=480, height=840, min_size=(380, 560))
    webview.start()
    return True


def watch_until_closed(max_idle=120, first_ping_wait=90):
    started = time.time()
    while True:
        time.sleep(2)
        if APP.last_ping:
            if time.time() - APP.last_ping > max_idle:
                return
        elif time.time() - started > first_ping_wait:
            return


def main():
    ensure_data_dir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    if try_webview(url):
        return
    browser = find_app_browser()
    if browser:
        profile = os.path.join(DATA_DIR, "window-profile")
        args = [
            browser,
            "--app=" + url,
            "--window-size=480,840",
            "--user-data-dir=" + profile,
            "--no-first-run",
            "--no-default-browser-check",
        ]
        started = time.time()
        try:
            proc = subprocess.Popen(args)
            proc.wait()
            if time.time() - started > 3:
                return  # the window was closed by the user
        except OSError:
            pass
    else:
        webbrowser.open(url)
    watch_until_closed()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        log_error()
        raise

