#!/usr/bin/env python3
"""Local video downloader: paste a link, get the file. Thin web UI over yt-dlp.

Run: double-click "Video DL.app" (build it with ./make_app.sh), or .venv/bin/python app.py
Closing the window quits the app and stops any running download.
"""
import html
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOST, PORT = "127.0.0.1", 0  # localhost only; real port picked at startup
PROCS = set()  # running yt-dlp processes, killed when the window closes
OUT_DIR = Path.home() / "Downloads"
BROWSERS = {"", "safari", "firefox", "chromium"}  # cookie sources for videos that need *your* login

PAGE = """<!doctype html><meta charset="utf-8"><title>Video DL</title>
<style>body{font:15px system-ui;max-width:760px;margin:40px auto;padding:0 16px}
input[type=url]{width:100%;padding:10px;font-size:15px;box-sizing:border-box}
button{padding:10px 18px;font-size:15px;margin-top:8px}
iframe{width:100%;height:360px;border:1px solid #ccc;margin-top:16px}</style>
<h1>Video DL</h1>
<form method="post" action="/dl" target="log">
<input type="url" name="url" placeholder="Paste a video page link" required autofocus>
<p>Cookies from: <select name="cookies"><option value="">none</option>
<option>safari</option><option>firefox</option><option>chromium</option></select>
&nbsp;<label><input type="checkbox" name="audio"> audio only (mp3)</label></p>
<button>Download</button></form>
<iframe name="log"></iframe>
<p>Saves to <code>{OUT}</code></p>"""


def build_cmd(url, cookies="", audio=False):
    """yt-dlp argv; list form so nothing passes through a shell."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Not an http(s) URL")
    if cookies not in BROWSERS:
        raise ValueError("Unknown cookie source")
    cmd = ["yt-dlp", "--newline", "-P", str(OUT_DIR), "-o", "%(title).150B [%(id)s].%(ext)s"]
    cmd += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"] if not audio else ["-x", "--audio-format", "mp3"]
    if cookies:
        cmd += ["--cookies-from-browser", cookies]
    return cmd + ["--", url]  # "--" stops a URL being read as an option


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send(200, PAGE.replace("{OUT}", html.escape(str(OUT_DIR))))

    def do_POST(self):
        # Block other websites from POSTing to this local server (CSRF).
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{HOST}:{PORT}" and origin != f"http://localhost:{PORT}":
            return self._send(403, "Forbidden origin")
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        form = {k: v[0] for k, v in parse_qs(body).items()}
        try:
            cmd = build_cmd(form.get("url", ""), form.get("cookies", ""), "audio" in form)
        except ValueError as e:
            return self._send(400, f"<pre>{html.escape(str(e))}</pre>")

        # Stream yt-dlp's output live into the page's log frame.
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<body style='font:13px monospace;white-space:pre-wrap'>")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        PROCS.add(proc)
        for line in proc.stdout:
            self.wfile.write(html.escape(line).encode())
            self.wfile.write(b"<script>scrollTo(0,1e9)</script>")
            self.wfile.flush()
        PROCS.discard(proc)
        msg = "\n✅ Done" if proc.wait() == 0 else f"\n❌ Failed (exit {proc.returncode})"
        self.wfile.write(f"<b>{msg}</b>".encode())

    def _send(self, code, text):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(text.encode())


def demo():
    assert "{OUT}" in PAGE and "<h1>" in PAGE
    assert build_cmd("https://x.com/v")[-2:] == ["--", "https://x.com/v"]
    assert "-x" in build_cmd("https://x.com/v", audio=True)
    assert "--cookies-from-browser" in build_cmd("https://x.com/v", "safari")
    for bad in ("file:///etc/passwd", "--exec=rm", "javascript:alert(1)"):
        try:
            build_cmd(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        demo()
    else:
        import webview  # pywebview: native macOS window (WebKit), lives in .venv

        server = ThreadingHTTPServer((HOST, 0), Handler)
        PORT = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        webview.create_window("Video DL", f"http://{HOST}:{PORT}", width=820, height=640)
        webview.start()  # blocks until the window is closed
        for p in list(PROCS):
            p.terminate()
