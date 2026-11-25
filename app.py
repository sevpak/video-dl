#!/usr/bin/env python3
"""Video DL: paste a link, get the file. A native macOS window over yt-dlp.

Run: double-click "Video DL.app" (build it with ./make_app.sh), or .venv/bin/python app.py
Closing the window quits the app and stops any running download.
Self-check: python3 app.py test
"""
import base64
import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

OUT_DIR = Path.home() / "Downloads"
UI = Path(__file__).with_name("ui.html")
BROWSERS = {"", "safari", "firefox", "chromium"}  # cookie sources for videos that need *your* login
VIDEO_FMT = ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
AUDIO_FMT = ["-x", "--audio-format", "mp3"]
PROGRESS = ("download:VDLP %(progress.downloaded_bytes)s "
            "%(progress.total_bytes,progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s")


def check(url, cookies):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("That doesn't look like a web link. Copy the address from your browser and try again.")
    if cookies not in BROWSERS:
        raise ValueError("Unknown browser")
    return ["--cookies-from-browser", cookies] if cookies else []


def build_cmd(url, cookies="", audio=False):
    """yt-dlp argv; list form so nothing passes through a shell."""
    extra = check(url, cookies)
    return ["yt-dlp", "--newline", "--no-playlist", "--no-warnings", "-P", str(OUT_DIR),
            "-o", "%(title).150B [%(id)s].%(ext)s", "--progress-template", PROGRESS,
            "--exec", "echo VDL_FILE:", *(AUDIO_FMT if audio else VIDEO_FMT), *extra,
            "--", url]  # "--" stops a URL being read as an option


def parse_line(line):
    """Turn one yt-dlp output line into an event for the UI, or None."""
    if line.startswith("VDLP "):
        num = lambda s: None if s in ("NA", "None") else float(s)
        done, total, speed, eta = (num(x) for x in line.split()[1:5])
        return {"kind": "progress", "done": done, "total": total, "speed": speed, "eta": eta}
    if line.startswith("VDL_FILE: "):
        return {"kind": "file", "path": line[len("VDL_FILE: "):].strip()}
    if line.startswith("[download] Destination:"):
        return {"kind": "stream"}
    if line.startswith(("[Merger]", "[ExtractAudio]", "[VideoConvertor]")):
        return {"kind": "finishing"}
    if line.startswith("ERROR:"):
        return {"kind": "error", "message": line[6:].strip()}
    return None


def stream_sizes(info, audio):
    """Byte sizes of the streams yt-dlp will fetch, so progress can be one smooth bar."""
    if audio:
        return [None]
    fmts = info.get("requested_formats") or [info]
    return [f.get("filesize") or f.get("filesize_approx") for f in fmts]


def fetch_thumb(url):
    """Thumbnail as a data: URL so the page can read its colors (no cross-origin taint)."""
    if not url or urlparse(url).scheme not in ("http", "https"):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            kind = r.headers.get_content_type()
            data = r.read(6_000_000)
        return f"data:{kind};base64,{base64.b64encode(data).decode()}" if kind.startswith("image/") else None
    except Exception:
        return None


class Api:
    """Methods the page calls via window.pywebview.api. Underscored names stay private."""

    def __init__(self):
        self._window = None
        self._procs = {}

    def clipboard(self):
        return subprocess.run(["pbpaste"], capture_output=True, text=True).stdout.strip()[:2000]

    def probe(self, url, cookies="", audio=False):
        try:
            cmd = ["yt-dlp", "-J", "--no-playlist", "--no-warnings",
                   *(AUDIO_FMT if audio else VIDEO_FMT)[:2], *check(url, cookies), "--", url]
        except ValueError as e:
            return {"error": str(e)}
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if r.returncode:
            errs = [l[6:].strip() for l in r.stderr.splitlines() if l.startswith("ERROR:")]
            return {"error": errs[-1] if errs else "Couldn't read that page."}
        info = json.loads(r.stdout)
        return {
            "title": info.get("title") or "Untitled video",
            "uploader": info.get("uploader") or info.get("channel"),
            "domain": (info.get("webpage_url_domain") or urlparse(url).netloc).removeprefix("www."),
            "duration": info.get("duration"),
            "sizes": stream_sizes(info, audio),
            "thumb": fetch_thumb(info.get("thumbnail")),
        }

    def download(self, job, url, cookies="", audio=False):
        try:
            cmd = build_cmd(url, cookies, audio)
        except ValueError as e:
            return {"error": str(e)}
        threading.Thread(target=self._run, args=(job, cmd), daemon=True).start()
        return {"ok": True}

    def _run(self, job, cmd):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self._procs[job] = proc
        last = 0.0
        for line in proc.stdout:
            ev = parse_line(line) or {"kind": "log"}
            ev["line"] = line.rstrip()
            if ev["kind"] == "progress":
                now = time.monotonic()
                final = ev["done"] is not None and ev["done"] == ev["total"]
                if now - last < 0.08 and not final:
                    continue  # ~12 updates/s is plenty for smooth animation
                last = now
            self._emit(job, ev)
        code = proc.wait()
        self._procs.pop(job, None)
        self._emit(job, {"kind": "done", "ok": code == 0, "cancelled": code < 0})

    def _emit(self, job, ev):
        if self._window:
            self._window.evaluate_js(f"window.vdl && vdl.event({json.dumps(job)}, {json.dumps(ev)})")

    def cancel(self, job):
        proc = self._procs.get(job)
        if proc:
            proc.terminate()

    def reveal(self, path):
        p = Path(path).resolve()
        if p.is_relative_to(OUT_DIR.resolve()) and p.exists():  # only ever reveal our own downloads
            subprocess.run(["open", "-R", str(p)])

    def open_folder(self):
        subprocess.run(["open", str(OUT_DIR)])

    def _stop_all(self):
        for proc in list(self._procs.values()):
            proc.terminate()


def brand():
    """The launcher execs Python, so macOS would show 'Python' and its rocket.
    Rename the process before the app starts; set the Dock icon in polish()."""
    from Foundation import NSBundle
    info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
    if info is not None:
        info["CFBundleName"] = "Video DL"


def polish(window):
    """Native touches pywebview doesn't expose: keep the traffic lights on a frameless,
    full-height glass window, and use the window-background blur material."""
    import AppKit
    from PyObjCTools import AppHelper

    def apply():
        icon = AppKit.NSImage.alloc().initWithContentsOfFile_(str(Path(__file__).with_name("icon.png")))
        if icon:
            AppKit.NSApplication.sharedApplication().setApplicationIconImage_(icon)
        w = window.native
        for b in (AppKit.NSWindowCloseButton, AppKit.NSWindowMiniaturizeButton, AppKit.NSWindowZoomButton):
            w.standardWindowButton_(b).setHidden_(False)
        stack = [w.contentView()]
        while stack:
            v = stack.pop()
            if isinstance(v, AppKit.NSVisualEffectView):
                v.setMaterial_(AppKit.NSVisualEffectMaterialUnderWindowBackground)
            stack.extend(v.subviews())

    window.events.shown.wait(10)
    AppHelper.callAfter(apply)


def demo():
    assert build_cmd("https://x.com/v")[-2:] == ["--", "https://x.com/v"]
    assert "-x" in build_cmd("https://x.com/v", audio=True)
    assert "--cookies-from-browser" in build_cmd("https://x.com/v", "safari")
    for bad in ("file:///etc/passwd", "--exec=rm", "javascript:alert(1)"):
        try:
            build_cmd(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert parse_line("VDLP 50 100 2000.5 3\n") == {"kind": "progress", "done": 50, "total": 100, "speed": 2000.5, "eta": 3}
    assert parse_line("VDLP 50 NA NA NA")["total"] is None
    assert parse_line("VDL_FILE: /a b/c.mp4\n") == {"kind": "file", "path": "/a b/c.mp4"}
    assert parse_line("ERROR: [youtube] x: Private video")["message"] == "[youtube] x: Private video"
    assert parse_line("[youtube] Extracting URL") is None
    assert stream_sizes({"requested_formats": [{"filesize": 9}, {"filesize_approx": 1}]}, False) == [9, 1]
    assert stream_sizes({"filesize": 5}, False) == [5] and stream_sizes({}, True) == [None]
    assert "window.vdl = {" in UI.read_text()  # the page's receiver for _emit
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        demo()
    else:
        import webview  # pywebview: native macOS window (WebKit), lives in .venv

        brand()
        api = Api()
        api._window = webview.create_window(
            "Video DL", html=UI.read_text(), js_api=api, width=600, height=760, min_size=(520, 620),
            frameless=True, easy_drag=False, transparent=True, vibrancy=True)
        webview.start(polish, api._window)  # blocks until the window is closed
        api._stop_all()
