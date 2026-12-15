"""Shared helpers for every channel: paths, JSON files, the log, the channel's config, and the tools on PATH.

Each channel lives in its own folder (channels/<key>/) with its own config.json, data/, ready/, posted/, secrets/
and logs/. CHANNEL_HOME picks the folder; run.py sets it for you:

    python run.py <channel-key> <command>

Without CHANNEL_HOME the repo root is used (stats.py works across all channels from there).
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess

REPO = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.environ.get("CHANNEL_HOME") or REPO)

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
YTDLP = shutil.which("yt-dlp") or "/opt/homebrew/bin/yt-dlp"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}


def p(*parts):
    """Path inside the current channel folder (CHANNEL_HOME)."""
    return os.path.join(ROOT, *parts)


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, obj):
    """Write atomically (temp file + rename), so a crash never leaves half a JSON file.
    The temp file is flushed to disk before the rename. If the process dies after that and
    before the rename, recover_json() puts the complete temp file in place."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def recover_json(path):
    """Adopt a complete temp file left by a crash in save_json. A half-written temp is left alone."""
    tmp = path + ".tmp"
    if not os.path.exists(tmp):
        return False
    try:
        with open(tmp) as f:
            json.load(f)
    except (OSError, json.JSONDecodeError):
        return False
    os.replace(tmp, path)
    return True


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    os.makedirs(p("logs"), exist_ok=True)
    with open(p("logs", "autopilot.log"), "a") as f:
        f.write(line + "\n")


CFG = load_json(p("config.json"), {})


def probe(path):
    """Width, height (after rotation), fps and duration of a video file, or None if it has no video stream."""
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate,codec_name:stream_side_data=rotation:format=duration",
         "-of", "json", path], capture_output=True, text=True)
    j = json.loads(out.stdout or "{}")
    if not j.get("streams"):
        return None
    s = j["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    rot = 0
    for sd in s.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) % 180 == 90:
        w, h = h, w
    num, den = (s.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    return {"w": w, "h": h, "fps": round(fps, 3), "dur": float(j.get("format", {}).get("duration") or 0),
            "codec": s.get("codec_name")}


def has_audio(path):
    """True when the file has at least one audio stream."""
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    return bool(r.stdout.strip())


def mean_volume_db(path):
    """Mean loudness of the whole file in dB (ffmpeg volumedetect), or None if it can't be read.
    A file can have an audio stream that is pure silence; this catches that."""
    r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    for line in (r.stderr or "").splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].split("dB")[0])
            except ValueError:
                return None
    return None


def source_id(path):
    st = os.stat(path)
    return hashlib.sha1(f"{os.path.basename(path)}|{st.st_size}".encode()).hexdigest()[:12]


def free_gb():
    st = os.statvfs(ROOT)
    return st.f_bavail * st.f_frsize / 1e9


def ytdlp_json(args, timeout=120):
    r = subprocess.run([YTDLP, "--no-warnings", "-J", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError((r.stderr or "no output").strip().splitlines()[-1][:200])
    return json.loads(r.stdout)


def best_video(info):
    vs = [f for f in info.get("formats", []) if f.get("vcodec") not in (None, "none") and f.get("height")]
    return max(vs, key=lambda f: (f["height"] * (f.get("width") or 0), f.get("fps") or 0, f.get("tbr") or 0), default=None)


def views_at(snaps, slot, hours=48):
    """Views `hours` after `slot` (aware datetime), interpolated between snapshots [{t, views}]. None if too young
    or no snapshot after that point. If the first snapshot came later, it is scaled back by time (rough)."""
    snaps = sorted(snaps, key=lambda s: s["t"])
    target = slot + dt.timedelta(hours=hours)
    after = [s for s in snaps if dt.datetime.fromisoformat(s["t"]) >= target]
    before = [s for s in snaps if dt.datetime.fromisoformat(s["t"]) < target]
    if after and before:
        a, b = before[-1], after[0]
        ta, tb = dt.datetime.fromisoformat(a["t"]), dt.datetime.fromisoformat(b["t"])
        f = (target - ta).total_seconds() / max(1, (tb - ta).total_seconds())
        return a["views"] + (b["views"] - a["views"]) * f
    if after:
        b = after[0]
        return b["views"] * hours / max(hours, (dt.datetime.fromisoformat(b["t"]) - slot).total_seconds() / 3600)
    return None


def ready_count():
    if not os.path.isdir(p("ready")):
        return 0
    return len([f for f in os.listdir(p("ready")) if f.endswith(".mp4") and not f.endswith(".part.mp4")])


def notify(msg):
    """Desktop notification on a Mac; silently does nothing elsewhere."""
    if shutil.which("osascript"):
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "shorts-autopilot"'],
                       capture_output=True)
