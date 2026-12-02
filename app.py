# -*- coding: utf-8 -*-
"""
مستخرج الصوت — يفصل الصوت عن ملفات الفيديو ويحفظه بصيغة MP3 (عبر FFmpeg المضمّن).
"""
import concurrent.futures as cf
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

APP_NAME = "مستخرج الصوت"
APP_VERSION = "1.0.0"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".3gp", ".mpg", ".mpeg", ".ts", ".mts", ".m2ts",
             ".vob", ".ogv", ".f4v", ".asf", ".divx", ".rm", ".rmvb",
             ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".wma", ".amr", ".mp3")


def resource_path(*parts):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def data_dir():
    d = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "AudioExtractor")
    os.makedirs(d, exist_ok=True)
    return d


def log(msg):
    try:
        with open(os.path.join(data_dir(), "debug.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


def tool(name):
    exe = name + (".exe" if sys.platform == "win32" else "")
    p = resource_path("ffmpeg", exe)
    if os.path.isfile(p):
        return p
    return shutil.which(name)


def safe(fn):
    @functools.wraps(fn)
    def w(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:
            log(traceback.format_exc())
            return {"__error": str(e) or e.__class__.__name__}
    return w


def _first(res):
    if not res:
        return None
    if isinstance(res, (list, tuple)):
        return res[0] if res else None
    return str(res)


def _dialog_const(name):
    import webview
    fd = getattr(webview, "FileDialog", None)
    return getattr(fd, name) if fd is not None else getattr(webview, name + "_DIALOG")


# ================================================================ FFmpeg
def probe(path):
    """المدة ووجود مسار صوتي."""
    exe = tool("ffprobe")
    if not exe:
        raise RuntimeError("ffprobe غير موجود")
    r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       capture_output=True, timeout=60, creationflags=NO_WINDOW)
    try:
        d = json.loads(r.stdout.decode("utf-8", "ignore") or "{}")
    except Exception:
        d = {}
    streams = d.get("streams", [])
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    dur = 0.0
    try:
        dur = float(d.get("format", {}).get("duration") or 0)
    except Exception:
        pass
    if not dur and audio:
        try:
            dur = float(audio[0].get("duration") or 0)
        except Exception:
            pass
    return {"duration": dur, "audio": len(audio), "video": any(s.get("codec_type") == "video" for s in streams),
            "acodec": audio[0].get("codec_name") if audio else None}


def unique_path(p):
    if not os.path.exists(p):
        return p
    base, ext = os.path.splitext(p)
    i = 1
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def build_cmd(src, dst, o):
    cmd = [tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "libmp3lame"]
    q = str(o.get("quality", "192"))
    if q == "vbr":
        cmd += ["-q:a", "2"]
    else:
        cmd += ["-b:a", f"{int(q)}k"]
    if o.get("mono"):
        cmd += ["-ac", "1"]
    filters = []
    if o.get("normalize"):
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    if o.get("trim_silence"):
        filters.append("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.3")
    if filters:
        cmd += ["-af", ",".join(filters)]
    if o.get("sample_rate"):
        cmd += ["-ar", str(o["sample_rate"])]
    title = os.path.splitext(os.path.basename(dst))[0]
    cmd += ["-metadata", f"title={title}", "-id3v2_version", "3", "-progress", "pipe:1", "-nostats", "-f", "mp3", dst]
    return cmd


class Converter:
    def __init__(self):
        self.items = {}       # id -> item
        self.order = []
        self.lock = threading.Lock()
        self.pool = None
        self.procs = {}
        self.cancel = threading.Event()
        self.running = False

    def add(self, paths):
        added, skipped = [], 0
        known = {it["path"] for it in self.items.values()}
        for p in paths:
            if p in known:
                skipped += 1
                continue
            it = {"id": uuid.uuid4().hex[:10], "path": p, "name": os.path.basename(p), "size": os.path.getsize(p) if os.path.exists(p) else 0,
                  "status": "probing", "progress": 0.0, "error": None, "out": None, "duration": 0}
            with self.lock:
                self.items[it["id"]] = it
                self.order.append(it["id"])
            added.append(it)
        # الفحص بالتوازي
        def pr(it):
            try:
                info = probe(it["path"])
                it["duration"] = info["duration"]
                if not info["audio"]:
                    it["status"], it["error"] = "error", "لا يحتوي الملف على صوت"
                else:
                    it["status"] = "ready"
                    it["acodec"] = info["acodec"]
            except Exception as e:
                it["status"], it["error"] = "error", "تعذر قراءة الملف: " + str(e)
        with cf.ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(pr, added))
        return {"added": len(added), "skipped": skipped}

    def remove(self, ids):
        with self.lock:
            for i in ids:
                it = self.items.get(i)
                if it and it["status"] not in ("running",):
                    self.items.pop(i, None)
                    self.order.remove(i)

    def clear_done(self):
        self.remove([i for i in list(self.order) if self.items[i]["status"] in ("done", "error", "canceled")])

    def snapshot(self):
        with self.lock:
            items = [dict(self.items[i]) for i in self.order]
        tot = sum(max(1, it["duration"]) for it in items if it["status"] not in ("error",)) or 1
        doneish = sum(max(1, it["duration"]) * (1 if it["status"] == "done" else it["progress"]) for it in items if it["status"] not in ("error",))
        return {"items": items, "running": self.running, "overall": doneish / tot}

    def start(self, opts):
        if self.running:
            return False
        if not tool("ffmpeg"):
            raise RuntimeError("FFmpeg غير موجود")
        self.cancel.clear()
        todo = [self.items[i] for i in self.order if self.items[i]["status"] in ("ready", "canceled", "error") and self.items[i].get("error") != "لا يحتوي الملف على صوت"]
        if not todo:
            return False
        for it in todo:
            it["status"], it["progress"], it["error"] = "queued", 0.0, None
        self.running = True
        workers = max(1, min(int(opts.get("parallel") or 2), 8))
        threading.Thread(target=self._run, args=(todo, opts, workers), daemon=True).start()
        return True

    def _run(self, todo, opts, workers):
        try:
            with cf.ThreadPoolExecutor(max_workers=workers) as ex:
                list(ex.map(lambda it: self._one(it, opts), todo))
        finally:
            self.running = False

    def _one(self, it, o):
        if self.cancel.is_set():
            it["status"] = "canceled"
            return
        src = it["path"]
        outdir = o.get("outdir") or os.path.dirname(src)
        os.makedirs(outdir, exist_ok=True)
        dst = unique_path(os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ".mp3"))
        if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(src)):
            dst = unique_path(os.path.splitext(dst)[0] + " (صوت).mp3")
        tmp = dst + ".part"
        it["status"] = "running"
        t0 = time.time()
        try:
            proc = subprocess.Popen(build_cmd(src, tmp, o), stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            self.procs[it["id"]] = proc
            err_tail = []

            def read_err():
                for line in proc.stderr:
                    err_tail.append(line.decode("utf-8", "ignore").strip())
                    del err_tail[:-15]
            te = threading.Thread(target=read_err, daemon=True)
            te.start()
            dur = it["duration"] or 0
            for raw in proc.stdout:
                line = raw.decode("utf-8", "ignore").strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        us = int(line.split("=")[1])
                        if dur > 0:
                            it["progress"] = max(0.0, min(0.999, us / 1e6 / dur))
                    except ValueError:
                        pass
                if self.cancel.is_set():
                    proc.kill()
                    break
            proc.wait()
            te.join(2)
            if self.cancel.is_set():
                it["status"] = "canceled"
                if os.path.exists(tmp):
                    os.remove(tmp)
                return
            if proc.returncode != 0 or not os.path.exists(tmp):
                msg = next((l for l in reversed(err_tail) if l and not l.startswith("[")), "") or "فشل التحويل"
                raise RuntimeError(msg)
            os.replace(tmp, dst)
            it["status"], it["progress"], it["out"] = "done", 1.0, dst
            it["out_size"] = os.path.getsize(dst)
            it["secs"] = round(time.time() - t0, 1)
        except Exception as e:
            it["status"], it["error"] = "error", str(e)
            log(f"{src}: {e}")
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass
        finally:
            self.procs.pop(it["id"], None)

    def stop(self):
        self.cancel.set()
        for p in list(self.procs.values()):
            try:
                p.kill()
            except Exception:
                pass


def scan(paths, recursive=True):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                for f in sorted(files):
                    if f.lower().endswith(VIDEO_EXT):
                        out.append(os.path.join(root, f))
                if not recursive:
                    break
        elif os.path.isfile(p) and p.lower().endswith(VIDEO_EXT):
            out.append(p)
    return out


# ================================================================ واجهة البرنامج
class Api:
    def __init__(self, dev=False):
        self._dev = dev
        self._window = None
        self._conv = Converter()
        self._last_dir = None
        self._settings_path = os.path.join(data_dir(), "settings.json")

    def _dlg(self, kind, **kw):
        if self._dev:
            return None
        for opts in (dict(kw, directory=self._last_dir or os.path.expanduser("~")), kw):
            try:
                return self._window.create_file_dialog(_dialog_const(kind), **opts)
            except Exception as e:
                log("dialog: " + repr(e))
        return None

    @safe
    def info(self):
        return {"version": APP_VERSION, "ffmpeg": bool(tool("ffmpeg")), "ffprobe": bool(tool("ffprobe")), "cpu": os.cpu_count() or 2}

    @safe
    def get_settings(self):
        try:
            with open(self._settings_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    @safe
    def set_settings(self, d):
        cur = self.get_settings() or {}
        cur.update(d or {})
        with open(self._settings_path, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
        return True

    @safe
    def pick_files(self):
        res = self._dlg("OPEN", allow_multiple=True, file_types=(
            "ملفات الفيديو (*.mp4;*.mkv;*.avi;*.mov;*.wmv;*.flv;*.webm;*.m4v;*.3gp;*.mpg;*.mpeg;*.ts;*.mts;*.vob;*.ogv)",
            "ملفات صوت (*.m4a;*.wav;*.ogg;*.opus;*.flac;*.aac;*.wma;*.amr)", "كل الملفات (*.*)"))
        paths = list(res) if isinstance(res, (list, tuple)) else ([res] if res else [])
        if paths:
            self._last_dir = os.path.dirname(paths[0])
        return paths

    @safe
    def pick_folder(self):
        p = _first(self._dlg("FOLDER"))
        if p:
            self._last_dir = p
        return p

    @safe
    def add_paths(self, paths, recursive=True):
        files = scan(paths or [], recursive)
        r = self._conv.add(files)
        r["found"] = len(files)
        return r

    @safe
    def status(self):
        return self._conv.snapshot()

    @safe
    def start(self, opts):
        return self._conv.start(opts or {})

    @safe
    def stop(self):
        self._conv.stop()
        return True

    @safe
    def remove(self, ids):
        self._conv.remove(ids or [])
        return True

    @safe
    def clear_done(self):
        self._conv.clear_done()
        return True

    @safe
    def clear_all(self):
        self._conv.remove(list(self._conv.order))
        return True

    @safe
    def show_in_folder(self, path):
        if sys.platform == "win32":
            if path and os.path.isfile(path):
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            elif path:
                os.startfile(path if os.path.isdir(path) else os.path.dirname(path))
        return True

    @safe
    def open_file(self, path):
        if sys.platform == "win32":
            os.startfile(path)
        return True


def selftest(out_path):
    lines = []
    try:
        ff = tool("ffmpeg")
        lines.append(f"OK   ffmpeg path: {ff}")
        lines.append(f"OK   ffprobe path: {tool('ffprobe')}")
        tmpd = os.path.join(data_dir(), "selftest")
        os.makedirs(tmpd, exist_ok=True)
        vid = os.path.join(tmpd, "test video.mp4")
        subprocess.run([ff, "-hide_banner", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=2",
                        "-shortest", "-c:v", "mpeg4", "-c:a", "aac", vid], capture_output=True, creationflags=NO_WINDOW, timeout=60)
        info = probe(vid)
        lines.append(f"OK   probe: {info}")
        c = Converter()
        c.add([vid])
        c.start({"quality": "192", "outdir": tmpd})
        t0 = time.time()
        while c.running and time.time() - t0 < 60:
            time.sleep(0.2)
        it = c.snapshot()["items"][0]
        lines.append(("OK   " if it["status"] == "done" else "FAIL ") + f"convert: {it['status']} {it.get('error') or ''} {it.get('out_size', 0)} bytes")
    except Exception as e:
        lines.append("FAIL " + repr(e))
    try:
        import webview  # noqa
        lines.append("OK   import webview")
    except Exception as e:
        lines.append("FAIL import webview: " + repr(e))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def run_dev(port=8766):
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    api = Api(dev=True)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = open(resource_path("index.html"), "rb").read()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers(); self.wfile.write(body)

        def do_POST(self):
            name = self.path.split("/api/")[-1]
            args = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"[]")
            fn = getattr(api, name, None)
            res = fn(*args) if fn and not name.startswith("_") else {"__error": "unknown"}
            out = json.dumps(res, ensure_ascii=False, default=str).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.end_headers(); self.wfile.write(out)

    print(f"dev on http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def main():
    if "--selftest" in sys.argv:
        selftest(sys.argv[sys.argv.index("--selftest") + 1])
        return
    if "--dev" in sys.argv:
        run_dev()
        return
    import webview
    api = Api()
    window = webview.create_window(APP_NAME, url=resource_path("index.html"), js_api=api, width=1100, height=760,
                                   min_size=(860, 600), background_color="#FFFFFF")
    api._window = window

    def bind_drop():
        """سحب الملفات وإفلاتها: pywebview يعطي المسار الكامل للملف المسحوب."""
        try:
            from webview.dom import DOMEventHandler

            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                if paths:
                    window.evaluate_js(f"window.onDroppedPaths({json.dumps(paths, ensure_ascii=False)})")

            window.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True)
            window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception as e:
            log("drop bind failed: " + repr(e))
    window.events.loaded += bind_drop
    webview.start(gui="edgechromium", private_mode=False, storage_path=os.path.join(data_dir(), "webview"))


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:
        try:
            _f = open(os.path.join(data_dir(), "debug.log"), "a", encoding="utf-8", buffering=1)
        except Exception:
            _f = open(os.devnull, "w")
        sys.stdout = sys.stdout or _f
        sys.stderr = sys.stderr or _f
    main()
