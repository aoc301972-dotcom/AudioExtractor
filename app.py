# -*- coding: utf-8 -*-
"""
مستخرج الصوت — يفصل الصوت عن ملفات الفيديو ويحفظه بصيغة MP3 أو M4A أو OGG أو OPUS أو FLAC أو WAV (عبر FFmpeg المضمّن)،
مع قص مقطع محدد، وبيانات المقطع وصورة الغلاف، وتقسيم التسجيلات الطويلة إلى أجزاء.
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
APP_VERSION = "1.1.0"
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


# الصيغ المدعومة: الامتداد، المرمّز، الحاوية، هل تقبل صورة غلاف، هل الجودة قابلة للضبط
FORMATS = {
    "mp3":  {"ext": ".mp3",  "codec": ["-c:a", "libmp3lame"], "fmt": "mp3",  "cover": True,  "lossy": True},
    "m4a":  {"ext": ".m4a",  "codec": ["-c:a", "aac"],        "fmt": "mp4",  "cover": True,  "lossy": True},
    "ogg":  {"ext": ".ogg",  "codec": ["-c:a", "libvorbis"],  "fmt": "ogg",  "cover": False, "lossy": True},
    "opus": {"ext": ".opus", "codec": ["-c:a", "libopus"],    "fmt": "opus", "cover": False, "lossy": True},
    "flac": {"ext": ".flac", "codec": ["-c:a", "flac"],       "fmt": "flac", "cover": True,  "lossy": False},
    "wav":  {"ext": ".wav",  "codec": ["-c:a", "pcm_s16le"],  "fmt": "wav",  "cover": False, "lossy": False},
}


def build_cmd(src, dst, o, ss=0.0, t=None, meta=None, cover=None):
    F = FORMATS.get(o.get("format") or "mp3", FORMATS["mp3"])
    cmd = [tool("ffmpeg"), "-hide_banner", "-nostdin", "-y"]
    if ss and ss > 0:
        cmd += ["-ss", f"{ss:.3f}"]
    cmd += ["-i", src]
    use_cover = bool(cover and F["cover"] and os.path.isfile(cover))
    if use_cover:
        cmd += ["-i", cover]
    if t is not None:
        cmd += ["-t", f"{max(0.05, t):.3f}"]
    cmd += ["-map", "0:a:0", "-sn", "-dn"]
    if use_cover:
        cmd += ["-map", "1:v:0", "-c:v", "mjpeg", "-q:v", "3", "-vf", "scale='min(800,iw)':-2:flags=bicubic,format=yuvj420p", "-disposition:v:0", "attached_pic"]
        if F["fmt"] == "mp3":
            cmd += ["-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    cmd += F["codec"]
    if F["lossy"]:
        q = str(o.get("quality", "192"))
        if q == "vbr":
            cmd += {"mp3": ["-q:a", "2"], "m4a": ["-b:a", "224k"], "ogg": ["-q:a", "6"], "opus": ["-b:a", "160k", "-vbr", "on"]}[o.get("format") or "mp3"]
        else:
            k = int(q)
            if F["fmt"] == "opus":
                k = min(k, 256)
            cmd += ["-b:a", f"{k}k"]
    if o.get("mono"):
        cmd += ["-ac", "1"]
    filters = []
    if o.get("normalize"):
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    if o.get("trim_silence"):
        filters.append("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.3")
    if filters:
        cmd += ["-af", ",".join(filters)]
    if o.get("sample_rate") and F["fmt"] != "opus":
        cmd += ["-ar", str(o["sample_rate"])]
    meta = meta or {}
    if not meta.get("title"):
        meta["title"] = os.path.splitext(os.path.basename(dst))[0].replace(".part", "")
    for k in ("title", "artist", "album", "track", "date", "comment"):
        if meta.get(k):
            cmd += ["-metadata", f"{k}={meta[k]}"]
    if meta.get("album_artist") or meta.get("artist"):
        cmd += ["-metadata", f"album_artist={meta.get('album_artist') or meta.get('artist')}"]
    if F["fmt"] == "mp3":
        cmd += ["-id3v2_version", "3", "-write_id3v1", "1"]
    if F["fmt"] == "mp4":
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-nostats", "-f", F["fmt"], dst]
    return cmd


def plan_parts(s, e, split):
    """تقسيم المدة [s, e] إلى أجزاء: كل N دقيقة، أو N أجزاء متساوية."""
    total = max(0.0, e - s)
    split = split or {}
    mode, val = split.get("mode") or "none", float(split.get("value") or 0)
    if mode == "minutes" and val > 0:
        L = val * 60
        n = max(1, int(total // L) + (1 if total % L > 0.5 else 0))
        if n > 1 and total - (n - 1) * L < 15:   # جزء أخير قصير جداً يُضم إلى ما قبله
            n -= 1
        cuts = [s + i * L for i in range(n)] + [e]
    elif mode == "parts" and val >= 2:
        n = int(val)
        cuts = [s + total * i / n for i in range(n)] + [e]
    else:
        return [(s, e)]
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]


def parse_time(v):
    """يقبل ثواني أو mm:ss أو hh:mm:ss (بالأرقام العربية أو اللاتينية)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫،", "0123456789.,")).replace(",", ".")
    if not t:
        return None
    parts = t.split(":")
    sec = 0.0
    for p_ in parts:
        sec = sec * 60 + float(p_ or 0)
    return sec


def safe_name(n):
    n = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(n or "")).strip().strip(".")
    return n[:150] or "صوت"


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
                  "status": "probing", "progress": 0.0, "error": None, "out": None, "duration": 0,
                  "start": None, "end": None, "title": "", "artist": "", "album": ""}
            with self.lock:
                self.items[it["id"]] = it
                self.order.append(it["id"])
            added.append(it)
        # الفحص بالتوازي
        def pr(it):
            try:
                info = probe(it["path"])
                it["duration"] = info["duration"]
                it["video"] = info["video"]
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

    def update(self, iid, fields):
        it = self.items.get(iid)
        if not it or it["status"] in ("running", "queued"):
            return False
        for k in ("title", "artist", "album"):
            if k in fields:
                it[k] = str(fields[k] or "").strip()
        for k in ("start", "end"):
            if k in fields:
                v = parse_time(fields[k])
                it[k] = None if v is None else max(0.0, v)
        d = it.get("duration") or 0
        if it["start"] is not None and d and it["start"] >= d:
            raise ValueError("وقت البداية بعد نهاية المقطع")
        if it["end"] is not None and d and it["end"] >= d - 0.05:
            it["end"] = None
        if it["start"] is not None and it["end"] is not None and it["end"] <= it["start"]:
            raise ValueError("وقت النهاية يجب أن يكون بعد وقت البداية")
        if it["status"] in ("done", "canceled"):
            it["status"], it["progress"] = "ready", 0.0
        return dict(it)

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
        def span(it):
            d = it["duration"] or 0
            return max(1, (it.get("end") or d) - (it.get("start") or 0))
        tot = sum(span(it) for it in items if it["status"] not in ("error",)) or 1
        doneish = sum(span(it) * (1 if it["status"] == "done" else it["progress"]) for it in items if it["status"] not in ("error",))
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

    def _ffmpeg(self, it, cmd, on_secs):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        self.procs[it["id"]] = proc
        err_tail = []

        def read_err():
            for line in proc.stderr:
                err_tail.append(line.decode("utf-8", "ignore").strip())
                del err_tail[:-15]
        te = threading.Thread(target=read_err, daemon=True)
        te.start()
        for raw in proc.stdout:
            line = raw.decode("utf-8", "ignore").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    on_secs(int(line.split("=")[1]) / 1e6)
                except ValueError:
                    pass
            if self.cancel.is_set():
                proc.kill()
                break
        proc.wait()
        te.join(2)
        self.procs.pop(it["id"], None)
        return proc.returncode, err_tail

    def _thumb(self, it, at):
        """لقطة من الفيديو تُستعمل صورة غلاف."""
        d = os.path.join(data_dir(), "covers")
        os.makedirs(d, exist_ok=True)
        out = os.path.join(d, it["id"] + ".jpg")
        try:
            subprocess.run([tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-ss", f"{max(0, at):.2f}", "-i", it["path"], "-map", "0:v:0", "-frames:v", "1",
                            "-vf", "scale='min(800,iw)':-2", "-q:v", "3", out], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        except Exception as e:
            log("thumb: " + repr(e))
        return out if os.path.isfile(out) and os.path.getsize(out) > 500 else None

    def _one(self, it, o):
        if self.cancel.is_set():
            it["status"] = "canceled"
            return
        F = FORMATS.get(o.get("format") or "mp3", FORMATS["mp3"])
        src = it["path"]
        dur = it["duration"] or 0
        s = it.get("start") or 0.0
        e = it.get("end") or dur
        it["status"] = "running"
        t0 = time.time()
        tmps = []
        try:
            if dur and e <= s:
                raise RuntimeError("وقت النهاية يجب أن يكون بعد وقت البداية")
            segs = plan_parts(s, e, o.get("split")) if dur else [(s, None)]
            base = os.path.splitext(os.path.basename(src))[0]
            outdir = o.get("outdir") or os.path.dirname(src)
            if len(segs) > 1:
                outdir = os.path.join(outdir, safe_name(base))
            os.makedirs(outdir, exist_ok=True)
            cover = None
            if F["cover"]:
                if o.get("cover") == "video" and it.get("video"):
                    cover = self._thumb(it, s + ((e or s + 10) - s) * 0.1)
                    if cover:
                        tmps.append(cover)
                elif o.get("cover") == "image" and o.get("cover_path") and os.path.isfile(o["cover_path"]):
                    cover = o["cover_path"]
            title = it.get("title") or base
            meta = {"artist": it.get("artist") or o.get("artist") or "", "album": it.get("album") or o.get("album") or ""}
            if len(segs) > 1 and not meta["album"]:
                meta["album"] = title
            total = max(1.0, sum(((b if b is not None else dur) - a) for a, b in segs))
            done_secs, outs = 0.0, []
            for n, (a, b) in enumerate(segs, 1):
                if len(segs) > 1:
                    fname = f"{base} - {n:02d}{F['ext']}"
                    m = dict(meta, title=f"{title} - الجزء {n}", track=f"{n}/{len(segs)}")
                else:
                    fname = base + F["ext"]
                    m = dict(meta, title=title)
                dst = unique_path(os.path.join(outdir, fname))
                if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(src)):
                    dst = unique_path(os.path.splitext(dst)[0] + " (صوت)" + F["ext"])
                tmp = dst + ".part"
                tmps.append(tmp)
                seg_len = (b if b is not None else dur) - a
                t = None if (b is None or (abs(b - dur) < 0.05 and len(segs) == 1)) else b - a
                cmd = build_cmd(src, tmp, o, ss=a, t=t, meta=m, cover=cover)
                code, err = self._ffmpeg(it, cmd, lambda x, d0=done_secs: it.__setitem__("progress", max(0.0, min(0.999, (d0 + x) / total))))
                if self.cancel.is_set():
                    it["status"] = "canceled"
                    return
                if code != 0 or not os.path.exists(tmp):
                    msg = next((l for l in reversed(err) if l and not l.startswith("[")), "") or "فشل التحويل"
                    raise RuntimeError(msg)
                os.replace(tmp, dst)
                tmps.remove(tmp)
                outs.append(dst)
                done_secs += max(0.0, seg_len)
            it["status"], it["progress"], it["out"], it["outs"] = "done", 1.0, outs[0], outs
            it["out_size"] = sum(os.path.getsize(x) for x in outs)
            it["secs"] = round(time.time() - t0, 1)
        except Exception as ex:
            it["status"], it["error"] = "error", str(ex)
            log(f"{src}: {ex}")
        finally:
            self.procs.pop(it["id"], None)
            for x in tmps:
                if x.endswith(".part") or os.path.dirname(x) == os.path.join(data_dir(), "covers"):
                    try:
                        os.remove(x)
                    except Exception:
                        pass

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
    def update_item(self, iid, fields):
        return self._conv.update(iid, fields or {})

    @safe
    def pick_image(self):
        res = self._dlg("OPEN", allow_multiple=False, file_types=("صور (*.jpg;*.jpeg;*.png;*.webp;*.bmp)", "كل الملفات (*.*)"))
        p = _first(res)
        if p:
            self._last_dir = os.path.dirname(p)
        return p

    @safe
    def image_data(self, path):
        """معاينة صغيرة لصورة الغلاف داخل الواجهة."""
        import base64
        if not path or not os.path.isfile(path) or os.path.getsize(path) > 15_000_000:
            return None
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp", "bmp": "bmp"}.get(ext, "jpeg")
        with open(path, "rb") as f:
            return f"data:image/{mime};base64," + base64.b64encode(f.read()).decode()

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
        shutil.rmtree(tmpd, ignore_errors=True)
        os.makedirs(tmpd, exist_ok=True)
        vid = os.path.join(tmpd, "test video.mp4")
        subprocess.run([ff, "-hide_banner", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-f", "lavfi", "-i", "testsrc=s=320x240:d=6",
                        "-shortest", "-c:v", "mpeg4", "-c:a", "aac", vid], capture_output=True, creationflags=NO_WINDOW, timeout=60)
        info = probe(vid)
        lines.append(f"OK   probe: {info}")
        for fmt in FORMATS:
            c = Converter()
            c.add([vid])
            iid = c.order[0]
            c.update(iid, {"start": "0:01", "end": "5", "title": "عنوان تجريبي", "artist": "المحاضر"})
            od = os.path.join(tmpd, fmt)
            c.start({"format": fmt, "quality": "128", "outdir": od, "cover": "video", "split": {"mode": "parts", "value": 2} if fmt in ("mp3", "m4a") else None})
            t0 = time.time()
            while c.running and time.time() - t0 < 90:
                time.sleep(0.2)
            it = c.snapshot()["items"][0]
            ok = it["status"] == "done" and all(os.path.getsize(x) > 1000 for x in it.get("outs") or [])
            d = probe(it["out"])["duration"] if ok else 0
            lines.append(("OK   " if ok else "FAIL ") + f"{fmt}: {it['status']} {it.get('error') or ''} parts={len(it.get('outs') or [])} dur={d:.1f} size={it.get('out_size', 0)}")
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



def free_port():
    """منفذ محلي فارغ لهذا البرنامج وحده — حتى لا يعرض برنامج آخر مفتوح واجهته داخل نافذتنا."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port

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
    webview.start(gui="edgechromium", private_mode=False, http_port=free_port(), storage_path=os.path.join(data_dir(), "webview"))


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:
        try:
            _f = open(os.path.join(data_dir(), "debug.log"), "a", encoding="utf-8", buffering=1)
        except Exception:
            _f = open(os.devnull, "w")
        sys.stdout = sys.stdout or _f
        sys.stderr = sys.stderr or _f
    main()
