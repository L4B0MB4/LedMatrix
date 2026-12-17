"""Small HTTP API for the clock.

  GET    /          web page to send messages and GIFs
  POST   /message   show a message below the time. JSON {"text": "...",
                    "color": "#ff8800", "seconds": 15}, or a plain-text body
                    with just the text. seconds 0 keeps it until the next one
  DELETE /message   drop the current and queued messages
  POST   /gif       play a GIF (or other image) full-screen. The body is the
                    file itself; query parameters: seconds (0 = until stopped
                    or replaced), fit = contain | cover | stretch
  DELETE /gif       stop the current and queued GIFs
  POST   /icon      turn the top-right icon on or off. Body: on/off, or a
                    HeadphoneDetector state (both/left/right = on,
                    none/no face = off after a delay), or JSON {"visible": true}
  GET    /icon      {"visible": true|false, "turning_off": true|false}
"""

import json
import queue
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_TEXT = 200
MAX_SECONDS = 600
MAX_BODY = 8192
MAX_GIF_BODY = 10 * 1024 * 1024

# Words /icon understands, including HeadphoneDetector's --on-change states.
# The detector's "off" states only take effect after a delay (see IconSwitch).
ICON_ON = {"on", "true", "1", "show", "both", "left", "right"}
ICON_OFF = {"off", "false", "0", "hide"}
ICON_OFF_DELAYED = {"none", "no face", "noface"}

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LED clock</title>
<style>
  :root { color-scheme: dark; }
  body { font: 16px system-ui, sans-serif; max-width: 28rem; margin: 2rem auto; padding: 0 1rem;
         background: #111; color: #eee; }
  h2 { margin-top: 2rem; font-size: 1.2rem; }
  input, button, select { font: inherit; padding: .6rem; border-radius: .4rem; border: 1px solid #444;
                          background: #222; color: #eee; }
  #text, #gif { width: 100%; box-sizing: border-box; }
  .row { display: flex; gap: .75rem; margin-top: .75rem; align-items: center; flex-wrap: wrap; }
  button { background: #e88a00; border: 0; color: #111; font-weight: 600; cursor: pointer; }
  button.secondary { background: #333; color: #eee; }
  .hint { color: #888; }
  #status { margin-top: 1.5rem; color: #aaa; min-height: 1.5em; }
</style></head>
<body>
<h1>LED clock</h1>

<h2>Message</h2>
<form id="form">
  <input id="text" maxlength="200" placeholder="Text and emojis, e.g. Dinner! &#x1F35D;" required autofocus>
  <div class="row">
    <label>Colour <input id="color" type="color" value="#ffffff"></label>
    <label>Seconds <input id="seconds" type="number" min="0" max="600" value="__SECONDS__" style="width:5rem"></label>
    <span class="hint">0 = keep it</span>
  </div>
  <div class="row"><button>Show</button><button type="button" id="clear" class="secondary">Clear</button></div>
</form>

<h2>GIF</h2>
<form id="gifform">
  <input id="gif" type="file" accept="image/gif,image/webp,image/png,image/jpeg" required>
  <div class="row">
    <label>Seconds <input id="gifseconds" type="number" min="0" max="600" value="__GIF_SECONDS__" style="width:5rem"></label>
    <label>Fit <select id="fit">
      <option value="contain">whole picture</option>
      <option value="cover">fill the panel</option>
      <option value="stretch">stretch</option>
    </select></label>
  </div>
  <div class="row"><button>Play</button><button type="button" id="stopgif" class="secondary">Stop</button></div>
</form>

<h2>Icon</h2>
<div class="row"><button type="button" id="iconon">On</button><button type="button" id="iconoff" class="secondary">Off</button>
  <span class="hint" id="iconstate"></span></div>

<div id="status"></div>
<script>
  const $ = id => document.getElementById(id);
  async function call(method, url, body, type) {
    try {
      const r = await fetch(url, { method, body, headers: body ? { 'Content-Type': type } : {} });
      const j = await r.json();
      $('status').textContent = r.ok ? j.status : (j.error || r.status);
    } catch (e) { $('status').textContent = 'Error: ' + e; }
  }
  $('form').onsubmit = e => { e.preventDefault();
    call('POST', '/message', JSON.stringify({ text: $('text').value, color: $('color').value,
                                              seconds: +$('seconds').value }), 'application/json'); };
  $('clear').onclick = () => call('DELETE', '/message');
  $('gifform').onsubmit = e => { e.preventDefault();
    const f = $('gif').files[0]; if (!f) return;
    $('status').textContent = 'Uploading and converting…';
    call('POST', `/gif?seconds=${+$('gifseconds').value}&fit=${$('fit').value}`, f, f.type || 'image/gif'); };
  $('stopgif').onclick = () => call('DELETE', '/gif');
  async function icon(state) {
    if (state) await call('POST', '/icon', state, 'text/plain');
    try { const j = await (await fetch('/icon')).json();
          $('iconstate').textContent = j.visible ? 'shown now' : 'hidden now'; } catch (e) {}
  }
  $('iconon').onclick = () => icon('on');
  $('iconoff').onclick = () => icon('off');
  icon();
</script>
</body></html>
"""


class BadRequest(ValueError):
    pass


def parse_color(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, (list, tuple)) and len(value) == 3:
        rgb = value
    elif isinstance(value, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        h = value.lstrip("#")
        rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    elif isinstance(value, str) and re.fullmatch(r"\d{1,3},\d{1,3},\d{1,3}", value):
        rgb = [int(v) for v in value.split(",")]
    else:
        raise BadRequest("color must be '#rrggbb', 'r,g,b' or [r, g, b]")
    if not all(isinstance(v, int) and 0 <= v <= 255 for v in rgb):
        raise BadRequest("colour values must be 0-255")
    return tuple(rgb)


def parse_seconds(value, default):
    if value is None:
        return float(default)
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            raise BadRequest("seconds must be a number")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_SECONDS:
        raise BadRequest(f"seconds must be between 0 (keep) and {MAX_SECONDS}")
    return float(value)


class Slot:
    """A queue of things to show, plus a flag to drop the current one."""

    def __init__(self, maxsize):
        self.queue = queue.Queue(maxsize=maxsize)
        self.clear = threading.Event()

    def has_waiting(self):
        return not self.queue.empty()

    def next(self):
        try:
            return self.queue.get_nowait()
        except queue.Empty:
            return None

    def clear_all(self):
        while self.next() is not None:
            pass
        self.clear.set()


class IconSwitch:
    """Whether the top-right icon is shown. 'On' works at once. A delayed
    'off' (from the detector) only hides the icon after `off_delay` seconds
    without an 'on' in between, so short detection dropouts don't make it
    blink. Plain 'off' hides it at once."""

    def __init__(self, visible=True, off_delay=10.0):
        self.lock = threading.Lock()
        self.visible = visible
        self.off_delay = off_delay
        self.off_since = None  # when a delayed 'off' started counting down

    def set(self, on, delayed, now):
        with self.lock:
            if on or not delayed:
                self.visible, self.off_since = on, None
            elif self.visible and self.off_since is None:
                self.off_since = now

    def shown(self, now):
        with self.lock:
            if self.off_since is not None and now - self.off_since >= self.off_delay:
                self.visible, self.off_since = False, None
            return self.visible

    def seconds_left(self, now):
        with self.lock:
            return None if self.off_since is None else max(0.0, self.off_delay - (now - self.off_since))


class Api:
    """Runs the HTTP server in a background thread.

    prepare_message(text, color, seconds) and prepare_gif(data, fit, seconds)
    turn requests into objects the display loop shows; they raise ValueError
    for input they cannot use."""

    def __init__(self, host, port, prepare_message, prepare_gif,
                 default_color, default_seconds, default_gif_seconds, icon_off_delay=10.0):
        self.icon = IconSwitch(True, icon_off_delay)  # read by the display loop
        self.messages = Slot(20)
        self.gifs = Slot(3)
        self.prepare_message = prepare_message
        self.prepare_gif = prepare_gif
        self.default_color = default_color
        self.default_seconds = default_seconds
        self.default_gif_seconds = default_gif_seconds
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.server.daemon_threads = True

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        print(f"API listening on http://{host}:{port}/", file=sys.stderr)

    @staticmethod
    def _parse_icon(content_type, body):
        if content_type.startswith("application/json"):
            try:
                data = json.loads(body)
            except json.JSONDecodeError as e:
                raise BadRequest(f"invalid JSON: {e}")
            if isinstance(data, dict) and isinstance(data.get("visible"), bool):
                return data["visible"], False
            word = data.get("state", "") if isinstance(data, dict) else data
        else:
            word = body
        word = " ".join(str(word).strip().strip('"\'').lower().split())
        if word in ICON_ON:
            return True, False
        if word in ICON_OFF:
            return False, False
        if word in ICON_OFF_DELAYED:
            return False, True
        raise BadRequest("send on/off, both/left/right/none/no face, or {\"visible\": true|false}")

    def _parse_message(self, content_type, body):
        if content_type.startswith("application/json"):
            try:
                data = json.loads(body)
            except json.JSONDecodeError as e:
                raise BadRequest(f"invalid JSON: {e}")
            if not isinstance(data, dict):
                raise BadRequest("JSON body must be an object")
        else:
            data = {"text": body}
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise BadRequest("text is required")
        text = " ".join(text.split())  # one line
        if len(text) > MAX_TEXT:
            raise BadRequest(f"text is longer than {MAX_TEXT} characters")
        color = parse_color(data.get("color"), self.default_color)
        return text, color, parse_seconds(data.get("seconds"), self.default_seconds)

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, payload, content_type="application/json; charset=utf-8"):
                body = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self, limit):
                length = int(self.headers.get("Content-Length") or 0)
                if length > limit:
                    self._send(413, {"error": f"body larger than {limit // 1024} KB"})
                    return None
                return self.rfile.read(length)

            def do_GET(self):
                if urlsplit(self.path).path == "/icon":
                    now = time.monotonic()
                    return self._send(200, {"visible": api.icon.shown(now),
                                            "turning_off": api.icon.seconds_left(now) is not None})
                if urlsplit(self.path).path in ("/", "/index.html"):
                    page = (PAGE.replace("__SECONDS__", f"{api.default_seconds:g}")
                                .replace("__GIF_SECONDS__", f"{api.default_gif_seconds:g}"))
                    self._send(200, page, "text/html; charset=utf-8")
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                url = urlsplit(self.path)
                if url.path == "/message":
                    body = self._body(MAX_BODY)
                    if body is None:
                        return
                    try:
                        text, color, seconds = api._parse_message(
                            self.headers.get("Content-Type", ""), body.decode("utf-8", errors="replace"))
                        api.messages.queue.put_nowait(api.prepare_message(text, color, seconds))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    except queue.Full:
                        return self._send(503, {"error": "too many messages waiting"})
                    waiting = api.messages.queue.qsize()
                    return self._send(202, {"status": f"Queued, {waiting} waiting" if waiting > 1 else "Showing soon"})

                if url.path == "/gif":
                    body = self._body(MAX_GIF_BODY)
                    if body is None:
                        return
                    if not body:
                        return self._send(400, {"error": "send the GIF file as the request body"})
                    query = {k: v[-1] for k, v in parse_qs(url.query).items()}
                    try:
                        seconds = parse_seconds(query.get("seconds"), api.default_gif_seconds)
                        anim = api.prepare_gif(body, query.get("fit", "contain"), seconds)
                        api.gifs.queue.put_nowait(anim)
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    except queue.Full:
                        return self._send(503, {"error": "too many GIFs waiting"})
                    frames = len(anim.frames)
                    waiting = api.gifs.queue.qsize()
                    status = f"{frames} frame{'s' if frames != 1 else ''}, " + (
                        f"queued, {waiting} waiting" if waiting > 1 else "playing soon")
                    return self._send(202, {"status": status.capitalize()})

                if url.path == "/icon":
                    body = self._body(MAX_BODY)
                    if body is None:
                        return
                    try:
                        on, delayed = api._parse_icon(self.headers.get("Content-Type", ""),
                                                      body.decode("utf-8", errors="replace"))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    now = time.monotonic()
                    api.icon.set(on, delayed, now)
                    visible, left = api.icon.shown(now), api.icon.seconds_left(now)
                    status = ("Icon on" if left is None else f"Icon off in {left:.0f} s unless it comes back on") \
                        if visible else "Icon off"
                    return self._send(200, {"status": status, "visible": visible})

                self._send(404, {"error": "not found"})

            def do_DELETE(self):
                path = urlsplit(self.path).path
                if path == "/message":
                    api.messages.clear_all()
                    return self._send(200, {"status": "Cleared"})
                if path == "/gif":
                    api.gifs.clear_all()
                    return self._send(200, {"status": "Stopped"})
                self._send(404, {"error": "not found"})

        return Handler
