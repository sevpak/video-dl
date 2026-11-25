#!/usr/bin/env python3
"""Video DL: paste a link, get the file. A native macOS window over yt-dlp.

Run: double-click "Video DL.app" (build it with ./make_app.sh), or .venv/bin/python app.py
Closing the window quits the app and stops any running download.
Self-check: python3 app.py test
"""
import base64
import json
import re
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
AUDIO_FMT = ["-x", "--audio-format", "mp3"]
# Machine-readable output. --print makes yt-dlp quiet, so --progress keeps these coming.
# The path is printed by yt-dlp itself: no --exec, because every fork() in yt-dlp's
# Python can hit a macOS crash in the child (SIGSEGV in Network's atfork handler).
OUTPUT = ["--progress",
          "--progress-template", "download:VDLP %(info.format_id)s %(progress.downloaded_bytes)s "
          "%(progress.total_bytes,progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s",
          "--progress-template", "postprocess:VDLPP %(progress.postprocessor)s %(progress.status)s",
          "--print", "after_move:VDL_FILE: %(filepath)s"]
CONVERTERS = {"Merger", "ExtractAudio", "VideoConvertor", "VideoRemuxer"}


def check(url, cookies):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("That doesn't look like a web link. Copy the address from your browser and try again.")
    if cookies not in BROWSERS:
        raise ValueError("Unknown browser")
    return ["--cookies-from-browser", cookies] if cookies else []


def video_fmt(height=None):
    """Best video up to `height` (None = best overall). At equal resolution prefer H.264 + AAC,
    which QuickTime plays; above 1080p YouTube only has VP9/AV1, so those are used there."""
    res = f"res:{int(height)}" if height else "res"
    return ["-f", "bv*+ba/b", "-S", f"{res},vcodec:h264,acodec:m4a", "--merge-output-format", "mp4"]


def safe_name(name):
    """A file name macOS accepts: no slashes/colons/control chars, not hidden, <= 200 bytes."""
    name = "".join("-" if c in "/:" else c for c in str(name or "") if c.isprintable())
    name = " ".join(name.split()).strip(" .")
    while len(name.encode()) > 200:
        name = name[:-1]
    return name.rstrip(" .")


def unique_name(folder, name):
    """'name', or 'name 2', 'name 3'... so we never collide with an existing file.
    (yt-dlp would treat a same-named file as already downloaded and skip.)"""
    taken = lambda n: any(folder.glob(glob_escape(n) + ".*"))
    n, i = name, 2
    while taken(n):
        n, i = f"{name} {i}", i + 1
    return n


def glob_escape(s):
    return "".join(f"[{c}]" if c in "*?[" else c for c in s)


FORMAT_ID = re.compile(r"\w[\w.\-]*(\+\w[\w.\-]*)?")  # e.g. "299+140", "mp4-1080p"; never "-x"


def build_cmd(url, cookies="", audio=False, fmt=None, name=None):
    """yt-dlp argv; list form so nothing passes through a shell.
    `fmt` is the exact format (e.g. "299+140") the quality picker resolved."""
    extra = check(url, cookies)
    if fmt and not FORMAT_ID.fullmatch(fmt):
        raise ValueError("Unknown quality")
    video = ["-f", fmt, "--merge-output-format", "mp4"] if fmt else video_fmt()
    name = safe_name(name)
    # "%" is template syntax in -o, so a literal % in the name is doubled
    out = name.replace("%", "%%") + ".%(ext)s" if name else "%(title).150B [%(id)s].%(ext)s"
    return ["yt-dlp", "--newline", "--no-playlist", "--no-warnings", "-P", str(OUT_DIR),
            "-o", out, *OUTPUT, *(AUDIO_FMT if audio else video), *extra,
            "--", url]  # "--" stops a URL being read as an option


def parse_line(line):
    """Turn one yt-dlp output line into an event for the UI, or None."""
    if line.startswith("VDLP "):
        num = lambda s: None if s in ("NA", "None") else float(s)
        fmt, *rest = line.split()[1:6]
        done, total, speed, eta = (num(x) for x in rest)
        return {"kind": "progress", "fmt": fmt, "done": done, "total": total, "speed": speed, "eta": eta}
    if line.startswith("VDL_FILE: "):
        return {"kind": "file", "path": line[len("VDL_FILE: "):].strip()}
    if line.startswith("VDLPP "):
        name, status = (line.split() + ["", ""])[1:3]
        return {"kind": "finishing"} if name in CONVERTERS and status == "started" else None
    if line.startswith("ERROR:"):
        return {"kind": "error", "message": line[6:].strip()}
    return None


CODEC_PREF = (("avc1", "h264"), ("vp09", "vp9"), ("av01",))  # codec families; mirrors -S vcodec:h264


def height_of(f):
    """Height from `height`, a 'WxH' resolution, or a '1080p' label (many sites only give those)."""
    if f.get("height"):
        return int(f["height"])
    m = re.search(r"\d+x(\d+)", f.get("resolution") or "")
    if m:
        return int(m[1])
    m = re.search(r"(?<!\d)(\d{3,4})p", f"{f.get('format_id') or ''} {f.get('format_note') or ''}")
    return int(m[1]) if m else None


def qualities(info):
    """One entry per available resolution, best first, with the exact streams to fetch for it
    (video + AAC audio when the video has no sound), a size, and whether QuickTime plays it.
    A missing codec means 'unknown', not 'none': many sites don't report codecs."""
    fmts = info.get("formats") or []
    codec = lambda f, k: f.get(k) or ""           # "" = unknown, "none" = absent
    size = lambda f: f.get("filesize") or f.get("filesize_approx")
    vids = [f for f in fmts if codec(f, "vcodec") != "none" and f.get("ext") != "mhtml" and height_of(f)]
    auds = [f for f in fmts if codec(f, "vcodec") == "none" and codec(f, "acodec") not in ("", "none")]
    audio = next((f for f in reversed(auds) if f["acodec"].startswith("mp4a")), auds[-1] if auds else None)
    rank = lambda f: next((i for i, fam in enumerate(CODEC_PREF) if codec(f, "vcodec").startswith(fam)), len(CODEC_PREF))
    out = []
    for h in sorted({height_of(f) for f in vids}, reverse=True):
        at = [f for f in vids if height_of(f) == h]
        # yt-dlp lists worst->best, so among the preferred codec take the last one with a known size
        best = min(rank(f) for f in at)
        pick = [f for f in at if rank(f) == best]
        v = next((f for f in reversed(pick) if size(f)), pick[-1])
        a = audio if codec(v, "acodec") == "none" else None
        vc = codec(v, "vcodec")
        out.append({
            "height": h,
            "fps": max(round(f.get("fps") or 0) for f in at),
            "format": f"{v['format_id']}+{a['format_id']}" if a else v["format_id"],
            "sizes": [size(v), size(a)] if a else [size(v)],
            "quicktime": vc.startswith(("avc1", "h264")) or (not vc and v.get("ext") == "mp4"),
        })
    return out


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
        self._cancelled = set()

    def clipboard(self):
        return subprocess.run(["pbpaste"], capture_output=True, text=True).stdout.strip()[:2000]

    def probe(self, url, cookies="", audio=False):
        try:
            cmd = ["yt-dlp", "-J", "--no-playlist", "--no-warnings",
                   *(AUDIO_FMT if audio else video_fmt())[:4], *check(url, cookies), "--", url]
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
            "qualities": qualities(info),
            "thumb": fetch_thumb(info.get("thumbnail")),
        }

    def download(self, job, url, cookies="", audio=False, fmt=None, name=None):
        try:
            name = safe_name(name)
            cmd = build_cmd(url, cookies, audio, fmt, unique_name(OUT_DIR, name) if name else None)
        except ValueError as e:
            return {"error": str(e)}
        threading.Thread(target=self._run, args=(job, cmd), daemon=True).start()
        return {"ok": True}

    def _run(self, job, cmd):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self._procs[job] = proc
        last, fmt, saved = 0.0, None, None
        for line in proc.stdout:
            ev = parse_line(line) or {"kind": "log"}
            ev["line"] = line.rstrip()
            if ev["kind"] == "file":
                saved = ev["path"]
            if ev["kind"] == "progress":
                if ev["fmt"] != fmt:  # a new stream (e.g. video, then audio) started
                    fmt = ev["fmt"]
                    self._emit(job, {"kind": "stream"})
                now = time.monotonic()
                final = ev["done"] is not None and ev["done"] == ev["total"]
                if now - last < 0.08 and not final:
                    continue  # ~12 updates/s is plenty for smooth animation
                last = now
            self._emit(job, ev)
        code = proc.wait()
        self._procs.pop(job, None)
        cancelled = job in self._cancelled
        # yt-dlp prints the path only once the file is final, so a crash after that is harmless
        ok = not cancelled and (code == 0 or bool(saved and Path(saved).exists()))
        self._emit(job, {"kind": "done", "ok": ok, "cancelled": cancelled, "code": code})

    def _emit(self, job, ev):
        if self._window:
            self._window.evaluate_js(f"window.vdl && vdl.event({json.dumps(job)}, {json.dumps(ev)})")

    def cancel(self, job):
        proc = self._procs.get(job)
        if proc:
            self._cancelled.add(job)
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
    assert parse_line("VDLP 137 50 100 2000.5 3\n") == {"kind": "progress", "fmt": "137", "done": 50, "total": 100, "speed": 2000.5, "eta": 3}
    assert parse_line("VDLP 137 50 NA NA NA")["total"] is None
    assert parse_line("VDLPP Merger started") == {"kind": "finishing"}
    assert parse_line("VDLPP MoveFiles started") is None and parse_line("VDLPP Merger finished") is None
    assert "--exec" not in build_cmd("https://x.com/v")
    assert safe_name(" ../My: video/\x07 cut.  ") == "-My- video- cut"
    assert safe_name("...") == "" and len(safe_name("é" * 300).encode()) <= 200
    assert "100%% real.%(ext)s" in build_cmd("https://x.com/v", name="100% real")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        assert unique_name(d, "clip") == "clip"
        (d / "clip.mp4").touch(); (d / "clip 2.mp3").touch(); (d / "a[1].mp4").touch()
        assert unique_name(d, "clip") == "clip 3" and unique_name(d, "a[1]") == "a[1] 2"
    assert parse_line("VDL_FILE: /a b/c.mp4\n") == {"kind": "file", "path": "/a b/c.mp4"}
    assert parse_line("ERROR: [youtube] x: Private video")["message"] == "[youtube] x: Private video"
    assert parse_line("[youtube] Extracting URL") is None
    assert "299+140" in build_cmd("https://x.com/v", fmt="299+140")
    for bad in ("best; rm", "a b", "-x"):
        try:
            build_cmd("https://x.com/v", fmt=bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert "res,vcodec:h264,acodec:m4a" in build_cmd("https://x.com/v")
    q = qualities({"formats": [
        {"format_id": "o", "vcodec": "none", "acodec": "opus", "filesize": 9},
        {"format_id": "a", "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 10},
        {"format_id": "v1", "height": 1080, "fps": 60, "vcodec": "vp9", "acodec": "none", "filesize": 300},
        {"format_id": "h1", "height": 1080, "fps": 60, "vcodec": "avc1.64", "acodec": "none", "filesize": 500},
        {"format_id": "av", "height": 2160, "vcodec": "av01.0", "acodec": "none", "filesize": 900},
        {"format_id": "vp9", "height": 2160, "vcodec": "vp9", "acodec": "none", "filesize": 1200},
        {"format_id": "vp9b", "height": 2160, "vcodec": "vp09.00.51", "acodec": "none"},  # same codec, no size: skip
        {"format_id": "c360", "height": 360, "fps": 30, "vcodec": "avc1", "acodec": "mp4a", "filesize": 50},  # combined
        {"format_id": "sb", "height": 27, "vcodec": "none", "acodec": "none"},  # storyboard
    ]})
    assert [x["height"] for x in q] == [2160, 1080, 360]
    assert q[0]["sizes"] == [1200, 10] and not q[0]["quicktime"]  # VP9 beats AV1, like yt-dlp
    assert q[1]["sizes"] == [500, 10] and q[1]["quicktime"] and q[1]["fps"] == 60
    assert q[2]["sizes"] == [50]  # already has audio
    assert q[0]["format"] == "vp9+a" and q[2]["format"] == "c360"
    # a site that reports no codecs and labels quality only in the format id / resolution
    g = qualities({"formats": [
        {"format_id": "mp4-240p", "ext": "mp4", "url": "u", "filesize": 27},
        {"format_id": "mp4-1080p", "ext": "mp4", "url": "u", "filesize": 455},
        {"format_id": "hd", "ext": "mp4", "resolution": "1280x720"},
        {"format_id": "sb0", "ext": "mhtml", "height": 90, "vcodec": "none"},
    ]})
    assert [(x["height"], x["format"], x["quicktime"]) for x in g] == [
        (1080, "mp4-1080p", True), (720, "hd", True), (240, "mp4-240p", True)]
    assert g[0]["sizes"] == [455]  # unknown acodec: assume it has sound, no extra audio
    assert qualities({}) == []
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
