"""ffprobe/ffmpeg helpers: probing, thumbnails and export command building."""
import json
import hashlib
import os
import time
import subprocess
import tempfile
import threading
from collections import deque
from dataclasses import dataclass


@dataclass
class VideoInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    size_bytes: int


def _rate(s):
    try:
        num, den = s.split("/")
        num, den = float(num), float(den)
        return num / den if den else 0.0
    except (ValueError, AttributeError):
        return 0.0


def probe(path):
    path = os.path.abspath(path)
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", path],
        capture_output=True, text=True)
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or "ffprobe no pudo leer el archivo.")
    d = json.loads(res.stdout)
    streams = d.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if v is None:
        raise ValueError("El archivo no tiene pista de video.")
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if "rotate" in v.get("tags", {}):
        rot = int(v["tags"]["rotate"])
    if abs(rot) % 180 == 90:  # ffmpeg/GStreamer auto-rotate, so work in display orientation
        w, h = h, w
    fps = _rate(v.get("avg_frame_rate")) or _rate(v.get("r_frame_rate")) or 30.0
    dur = float(d.get("format", {}).get("duration") or v.get("duration") or 0)
    return VideoInfo(
        path=path, duration=dur, width=w, height=h, fps=fps,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
        size_bytes=os.path.getsize(path))


def grab_thumb_png(path, t, height):
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
         "-vf", f"scale=-2:{height}", "-f", "image2pipe", "-c:v", "png", "-"],
        capture_output=True)
    return res.stdout if res.returncode == 0 and res.stdout else None


_kf_cache = {}


def keyframes(path):
    """Keyframe timestamps of the first video stream (demux only, no decoding)."""
    if path not in _kf_cache:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path],
            capture_output=True, text=True)
        kf = []
        for line in res.stdout.splitlines():
            pts, _, flags = line.partition(",")
            if "K" in flags:
                try:
                    kf.append(float(pts))
                except ValueError:
                    pass
        _kf_cache[path] = kf
    return _kf_cache[path]


PROXY_DIR = os.path.join(os.path.expanduser("~/.cache"), "recortador", "proxies")
PROXY_HEIGHT = 540
PROXY_GOP = 4
PROXY_MAX_AGE_DAYS = 7


def proxy_path(info):
    st = os.stat(info.path)
    key = f"{info.path}|{st.st_size}|{st.st_mtime_ns}".encode()
    return os.path.join(PROXY_DIR, hashlib.sha1(key).hexdigest()[:20] + ".mp4")


def clean_proxies():
    if not os.path.isdir(PROXY_DIR):
        return
    limit = time.time() - PROXY_MAX_AGE_DAYS * 86400
    for name in os.listdir(PROXY_DIR):
        p = os.path.join(PROXY_DIR, name)
        try:
            if os.path.getmtime(p) < limit or name.endswith(".part.mp4"):
                os.remove(p)
        except OSError:
            pass


def proxy_command(info, out):
    """Light copy with a keyframe every few frames so any seek decodes almost nothing."""
    short = min(info.width, info.height)
    scale = []
    if short > PROXY_HEIGHT:
        scale = ["-vf", (f"scale=-2:{PROXY_HEIGHT}" if info.width >= info.height
                         else f"scale={PROXY_HEIGHT}:-2")]
    return (["ffmpeg", "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
             "-i", info.path, "-map", "0:v:0", "-map", "0:a:0?"] + scale +
            ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "fastdecode",
             "-g", str(PROXY_GOP), "-crf", "25", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "128k", "-f", "mp4", out])


# ---------------------------------------------------------------- export settings

FORMATS = [
    # id, label, extension
    ("mp4", "MP4 (H.264) - compatible con todo", "mp4"),
    ("webm", "WebM (VP9) - más liviano", "webm"),
    ("mkv", "MKV (H.264)", "mkv"),
    ("gif", "GIF animado", "gif"),
    ("mp3", "MP3 (solo audio)", "mp3"),
    ("copy", "Original (misma calidad)", None),
]

QUALITIES = [
    ("high", "Alta"),
    ("med", "Media"),
    ("low", "Baja (archivo chico)"),
    ("size", "Tamaño objetivo (MB)"),
]

RESOLUTIONS = [("orig", "Original", 0), ("2160", "2160p (4K)", 2160), ("1440", "1440p", 1440),
               ("1080", "1080p", 1080), ("720", "720p", 720), ("480", "480p", 480),
               ("360", "360p", 360)]

FPS_OPTIONS = [("orig", "Original", 0), ("60", "60", 60), ("30", "30", 30),
               ("24", "24", 24), ("15", "15", 15), ("10", "10", 10)]

CRF = {"mp4": {"lossless": 14, "high": 18, "med": 23, "low": 28},
       "mkv": {"lossless": 14, "high": 18, "med": 23, "low": 28},
       "webm": {"lossless": 18, "high": 24, "med": 33, "low": 42}}
MP3_Q = {"high": 0, "med": 2, "low": 6, "size": 2}
AUDIO_KBPS = 128


@dataclass
class ExportSettings:
    start: float
    end: float
    out_path: str
    fmt: str = "mp4"
    quality: str = "high"
    target_mb: float = 10.0
    res: int = 0          # target short side; 0 = original
    fps: int = 0          # 0 = original
    mute: bool = False
    crop: tuple = None    # (x, y, w, h) in display pixels, or None
    note: str = None      # set by build_commands when it had to change the plan
    segments: list = None  # kept (start, end) pieces to join; None = just start..end

    @property
    def duration(self):
        return max(0.01, sum(b - a for a, b in self.segments or [(self.start, self.end)]))


def _even(v):
    return max(2, int(v) // 2 * 2)


def _video_filters(info, s):
    vf = []
    if s.crop:
        x, y, w, h = s.crop
        vf.append(f"crop={_even(w)}:{_even(h)}:{_even(x)}:{_even(y)}")
        cw, ch = _even(w), _even(h)
    else:
        cw, ch = info.width, info.height
    if s.res and min(cw, ch) > s.res:
        if cw >= ch:
            vf.append(f"scale=-2:{s.res}:flags=lanczos")
        else:
            vf.append(f"scale={s.res}:-2:flags=lanczos")
    fps = s.fps
    if s.fmt == "gif" and not fps:
        fps = min(20, round(info.fps))
    if fps and fps < info.fps - 0.01:
        vf.append(f"fps={fps}")
    return vf


def _join_segments(info, segments, video, audio):
    """Inputs and filter graph that glue the kept segments together as [cv] and/or [ca].

    One seeked input per segment, so the removed parts are never decoded.
    """
    inputs, chains, pads = [], [], ""
    for i, (a, b) in enumerate(segments):
        ss = max(0.0, a - 0.3 / info.fps)
        inputs += ["-ss", f"{ss:.4f}", "-t", f"{b - a:.4f}", "-i", info.path]
        if video:
            # Stop a fraction before b so no frame of the removed part slips in.
            chains.append(f"[{i}:v:0]trim=end={b - ss - 0.3 / info.fps:.4f},"
                          f"setpts='max(0,PTS-{a - ss:.4f}/TB)'[v{i}]")
            pads += f"[v{i}]"
        if audio:
            chains.append(f"[{i}:a:0]aresample=async=1:first_pts=0[a{i}]")
            pads += f"[a{i}]"
    chains.append(f"{pads}concat=n={len(segments)}:v={int(video)}:a={int(audio)}"
                  + ("[cv]" if video else "") + ("[ca]" if audio else ""))
    return inputs, ";".join(chains)


def build_commands(info, s, passlog_dir):
    """Returns the list of ffmpeg argv to run in sequence (two for 2-pass)."""
    dur = s.duration
    joined = bool(s.segments) and len(s.segments) > 1
    half = 0.5 / info.fps
    ss = max(0.0, s.start - 0.3 / info.fps)
    head = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
            "-ss", f"{ss:.4f}", "-i", info.path, "-t", f"{dur:.4f}"]
    audio = info.has_audio and not s.mute

    if s.fmt == "copy":
        on_key = any(abs(k - s.start) < half for k in keyframes(info.path))
        if on_key and not s.crop and not joined:
            cmd = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
                   "-ss", f"{s.start:.4f}", "-i", info.path, "-t", f"{dur:.4f}",
                   "-map", "0:v:0"] + (["-map", "0:a?"] if audio else ["-an"])
            return [cmd + ["-c", "copy", "-avoid_negative_ts", "make_zero", s.out_path]]
        # A stream copy can only start on a keyframe: re-encode near-losslessly instead.
        s.note = ("Al quitar fragmentos hay que unir el resto: se recodificó a calidad casi idéntica."
                  if joined else "El inicio no caía en un fotograma clave: se recodificó a calidad "
                  "casi idéntica para cortar exacto.")
        webm = s.out_path.lower().endswith(".webm")
        s.fmt, s.quality = ("webm" if webm else "mkv"), "lossless"

    if joined:
        with_video = s.fmt != "mp3"
        with_audio = not with_video or (audio and s.fmt != "gif")
        inputs, join = _join_segments(info, s.segments, with_video, with_audio)
        head = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-progress", "pipe:1"] + inputs

    if s.fmt == "mp3":
        if s.quality == "size":
            kbps = max(32, min(320, int(s.target_mb * 8192 / dur)))
            aq = ["-b:a", f"{kbps}k"]
        else:
            aq = ["-q:a", str(MP3_Q[s.quality])]
        src = ["-filter_complex", join, "-map", "[ca]"] if joined else ["-vn", "-map", "0:a:0"]
        return [head + src + ["-c:a", "libmp3lame"] + aq + [s.out_path]]

    vf = _video_filters(info, s)

    if s.fmt == "gif":
        colors = {"high": 256, "med": 128, "low": 64, "size": 128}[s.quality]
        chain = ",".join(vf) + "," if vf else ""
        src = f"{join};[cv]" if joined else "[0:v]"
        graph = (f"{src}{chain}split[a][b];[a]palettegen=max_colors={colors}:stats_mode=diff[p];"
                 f"[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle")
        return [head + ["-filter_complex", graph, "-an", "-loop", "0", s.out_path]]

    vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")  # yuv420p needs even dimensions
    vf.append("format=yuv420p")
    if joined:
        graph = f"{join};[cv]{','.join(vf)}[v]"
        base = head + ["-filter_complex", graph, "-map", "[v]"]
        # Pass 1 keeps the audio in the graph: it affects where each segment is joined.
        base1 = head + ["-filter_complex", graph + (";[ca]anullsink" if audio else ""), "-map", "[v]"]
    else:
        base = base1 = head + ["-map", "0:v:0", "-vf", ",".join(vf)]
    if s.fmt == "webm":
        vcodec = ["-c:v", "libvpx-vp9", "-row-mt", "1", "-deadline", "good", "-cpu-used", "3"]
        acodec = ["-c:a", "libopus", "-b:a", f"{AUDIO_KBPS}k"]
    else:
        vcodec = ["-c:v", "libx264", "-preset", "medium"]
        acodec = ["-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k"]
    amap = (["-map", "[ca]" if joined else "0:a:0"] + acodec) if audio else ["-an"]
    tail = ["-movflags", "+faststart"] if s.out_path.lower().endswith((".mp4", ".mov", ".m4v")) else []

    if s.quality != "size":
        crf = CRF[s.fmt][s.quality]
        rc = ["-crf", str(crf)] + (["-b:v", "0"] if s.fmt == "webm" else [])
        return [base + vcodec + rc + amap + tail + [s.out_path]]

    total_kbps = s.target_mb * 8192 / dur * 0.97  # small margin for container overhead
    v_kbps = max(50, int(total_kbps - (AUDIO_KBPS if audio else 0)))
    rc = ["-b:v", f"{v_kbps}k"]
    log = ["-passlogfile", os.path.join(passlog_dir, "pass")]
    # Same muxer in both passes: "-f null" syncs frames differently, and x264 can hang in
    # pass 2 when the frame counts don't match.
    muxer = {"mp4": "mp4", "webm": "webm", "mkv": "matroska"}[s.fmt]
    pass1 = base1 + vcodec + rc + log + ["-pass", "1", "-an", "-f", muxer, os.devnull]
    pass2 = base + vcodec + rc + log + ["-pass", "2"] + amap + tail + [s.out_path]
    return [pass1, pass2]


class FfmpegJob:
    """Runs ffmpeg commands in a thread; callbacks are invoked from that thread.

    `build` is called inside the thread (it may probe the file) and returns the argv list.
    """

    def __init__(self, build, duration, out_path, on_progress, on_done):
        self.build, self.duration, self.out_path = build, duration, out_path
        self.on_progress, self.on_done = on_progress, on_done
        self.proc = None
        self.cancelled = False

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def _run(self):
        tmp = tempfile.TemporaryDirectory(prefix="recortador_")
        err_tail = deque(maxlen=25)
        code = 0
        try:
            cmds = self.build(tmp.name)
        except Exception as e:  # noqa: BLE001
            tmp.cleanup()
            self.on_done(False, str(e))
            return
        dur = max(0.01, self.duration)
        n = len(cmds)
        for i, cmd in enumerate(cmds):
            if self.cancelled:
                break
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         stdin=subprocess.DEVNULL, text=True, cwd=tmp.name)
            threading.Thread(target=lambda p=self.proc: [err_tail.append(l) for l in p.stderr],
                             daemon=True).start()
            for line in self.proc.stdout:
                if line.startswith("out_time_us="):
                    try:
                        t = int(line.split("=", 1)[1]) / 1e6
                    except ValueError:
                        continue
                    self.on_progress((i + min(1.0, max(0.0, t / dur))) / n)
            code = self.proc.wait()
            if code != 0:
                break
        tmp.cleanup()
        if self.cancelled or code != 0:
            try:
                os.remove(self.out_path)
            except OSError:
                pass
        if self.cancelled:
            self.on_done(False, "Cancelado.")
        elif code != 0:
            self.on_done(False, "".join(err_tail).strip() or f"ffmpeg terminó con código {code}")
        else:
            self.on_done(True, None)


def export_job(info, settings, on_progress, on_done):
    settings.out_path = os.path.abspath(settings.out_path)
    return FfmpegJob(lambda tmp: build_commands(info, settings, tmp),
                     settings.duration, settings.out_path, on_progress, on_done)


def proxy_job(info, on_progress, on_done):
    """Builds the preview proxy into PROXY_DIR; on_done(ok, path_or_error)."""
    final = proxy_path(info)
    part = final[:-4] + ".part.mp4"
    os.makedirs(PROXY_DIR, exist_ok=True)

    def done(ok, err):
        if ok:
            os.replace(part, final)
            on_done(True, final)
        else:
            on_done(False, err)

    return FfmpegJob(lambda tmp: [proxy_command(info, part)], info.duration, part,
                     on_progress, done)
