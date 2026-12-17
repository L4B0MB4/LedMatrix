"""Small HTTP API for sending messages to the clock.

  GET    /          web page with a form to send a message
  POST   /message   show a message. JSON {"text": "...", "color": "#ff8800",
                    "seconds": 15}, or a plain-text body with just the text.
                    seconds 0 keeps the message until the next one arrives
  DELETE /message   drop the current and queued messages
"""

import json
import queue
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_TEXT = 200
MAX_SECONDS = 600
MAX_QUEUE = 20
MAX_BODY = 8192

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LED clock</title>
<style>
  :root { color-scheme: dark; }
  body { font: 16px system-ui, sans-serif; max-width: 28rem; margin: 2rem auto; padding: 0 1rem;
         background: #111; color: #eee; }
  input, button { font: inherit; padding: .6rem; border-radius: .4rem; border: 1px solid #444;
                  background: #222; color: #eee; }
  #text { width: 100%; box-sizing: border-box; }
  .row { display: flex; gap: .75rem; margin-top: .75rem; align-items: center; flex-wrap: wrap; }
  button { background: #e88a00; border: 0; color: #111; font-weight: 600; cursor: pointer; }
  #clear { background: #333; color: #eee; }
  #status { margin-top: 1rem; color: #aaa; min-height: 1.5em; }
</style></head>
<body>
<h1>LED clock</h1>
<form id="form">
  <input id="text" maxlength="200" placeholder="Text and emojis, e.g. Dinner! &#x1F35D;" required autofocus>
  <div class="row">
    <label>Colour <input id="color" type="color" value="#ffffff"></label>
    <label>Seconds <input id="seconds" type="number" min="0" max="600" value="__SECONDS__" style="width:5rem"></label>
    <span style="color:#888">0 = keep it</span>
  </div>
  <div class="row"><button>Show</button><button type="button" id="clear">Clear</button></div>
</form>
<div id="status"></div>
<script>
  const $ = id => document.getElementById(id);
  async function send(method, body) {
    try {
      const r = await fetch('/message', { method, headers: { 'Content-Type': 'application/json' },
                                          body: body && JSON.stringify(body) });
      const j = await r.json();
      $('status').textContent = r.ok ? j.status : (j.error || r.status);
    } catch (e) { $('status').textContent = 'Error: ' + e; }
  }
  $('form').onsubmit = e => { e.preventDefault();
    send('POST', { text: $('text').value, color: $('color').value, seconds: +$('seconds').value }); };
  $('clear').onclick = () => send('DELETE');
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


class Api:
    """Runs the HTTP server in a background thread. `prepare(text, color,
    seconds)` turns a request into something the display loop can show."""

    def __init__(self, host, port, prepare, default_color, default_seconds):
        self.queue = queue.Queue(maxsize=MAX_QUEUE)
        self.clear = threading.Event()
        self.prepare = prepare
        self.default_color = default_color
        self.default_seconds = default_seconds
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.server.daemon_threads = True

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        print(f"Message API listening on http://{host}:{port}/", file=sys.stderr)

    def has_waiting(self):
        return not self.queue.empty()

    def next_message(self):
        try:
            return self.queue.get_nowait()
        except queue.Empty:
            return None

    def _parse(self, content_type, body):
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
        seconds = data.get("seconds", self.default_seconds)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= MAX_SECONDS:
            raise BadRequest(f"seconds must be between 0 (keep) and {MAX_SECONDS}")
        return text, color, float(seconds)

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

            def do_GET(self):
                if self.path in ("/", "/index.html"):
                    page = PAGE.replace("__SECONDS__", str(int(api.default_seconds)))
                    self._send(200, page, "text/html; charset=utf-8")
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                if self.path != "/message":
                    return self._send(404, {"error": "not found"})
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._send(413, {"error": "body too large"})
                body = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    text, color, seconds = api._parse(self.headers.get("Content-Type", ""), body)
                    item = api.prepare(text, color, seconds)
                    api.queue.put_nowait(item)
                except BadRequest as e:
                    return self._send(400, {"error": str(e)})
                except queue.Full:
                    return self._send(503, {"error": "too many messages waiting"})
                waiting = api.queue.qsize()
                self._send(202, {"status": f"Queued, {waiting} waiting" if waiting > 1 else "Showing soon"})

            def do_DELETE(self):
                if self.path != "/message":
                    return self._send(404, {"error": "not found"})
                while api.next_message() is not None:
                    pass
                api.clear.set()
                self._send(200, {"status": "Cleared"})

        return Handler
