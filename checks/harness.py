"""Temp channels, a fake YouTube client, and the PASS/FAIL/KNOWN tally."""
import datetime as dt
import json
import os
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

DELETE_RE_SRC = (
    r"\.videos\(\)\s*\.delete\b"
    r"|\.thumbnails\(\)\s*\.delete\b"
    r"|\.comments\(\)\s*\.delete\b"
    r"|\.playlistItems\(\)\s*\.delete\b"
    r"|\.playlists\(\)\s*\.delete\b"
    r"|\.captions\(\)\s*\.delete\b"
)


class Tally:
    def __init__(self):
        self.rows = []
        self.bad = 0

    def line(self, name, number, status, detail=""):
        self.rows.append((name, number, status, detail))
        extra = f" — {detail}" if detail else ""
        print(f"{name}: {number} {status}{extra}", flush=True)
        if status == "FAIL":
            self.bad += 1

    def ok(self, name, number, detail=""):
        self.line(name, number, "PASS", detail)

    def fail(self, name, number, detail=""):
        self.line(name, number, "FAIL", detail)

    def known(self, name, number, detail=""):
        self.line(name, number, "KNOWN", detail)


def repo_path(*parts):
    return os.path.join(ROOT, *parts)


def load_example_config():
    with open(repo_path("channels", "example", "config.json")) as f:
        return json.load(f)


def fresh_channel(patch=None, token=True):
    import tempfile
    tmp = tempfile.mkdtemp(prefix="verify-math-")
    cfg = load_example_config()
    cfg["post"].update(
        enabled=True, channel_id="CH1", per_day=2, times=["12:00", "19:00"],
        horizon_hours=48, lead_minutes=0, titles=["Owner title"],
        titles_from_manifest=False, title_rule="list", thumbnails=False,
    )
    cfg["make"]["length_test"]["enabled"] = False
    cfg["make"]["tests"]["layout"]["enabled"] = False
    cfg["make"]["tests"]["hook"]["enabled"] = False
    cfg["find"]["enabled"] = False
    cfg["inbox"]["enabled"] = True
    if patch:
        patch(cfg)
    with open(os.path.join(tmp, "config.json"), "w") as f:
        json.dump(cfg, f)
    for d in ("inbox", "ready", "posted", "review", "logs", "secrets", "data/manifests", "library"):
        os.makedirs(os.path.join(tmp, *d.split("/")), exist_ok=True)
    if token:
        with open(os.path.join(tmp, "secrets", "yt_token.pkl"), "wb") as f:
            f.write(b"token")
    return tmp


def bind(home):
    """Point the imported pipeline modules at one channel folder."""
    import common
    import post
    import clipper
    home = os.path.abspath(home)
    os.environ["CHANNEL_HOME"] = home
    common.ROOT = home
    common.CFG = common.load_json(common.p("config.json"), {})
    post.CFG = common.CFG
    post.PC = common.CFG.get("post", {})
    post.LEDGER = common.p("data", "posted.json")
    post.TOKEN = common.p("secrets", "yt_token.pkl")
    post.CHANNEL = common.p("secrets", "yt_channel.json")
    post.NAME = common.CFG.get("channel_name") or os.path.basename(home)
    clipper.HERE = home
    clipper.CFG = common.CFG
    clipper.FC = common.CFG.get("find", {})
    clipper.MC = common.CFG.get("make", {})
    clipper.IC = common.CFG.get("inbox", {"enabled": True})
    clipper.SEEN = common.p("data", "downloads.json")
    clipper.PC_TITLES = (common.CFG.get("post") or {}).get("title_rule")
    clipper.LABEL = os.path.basename(home)
    return common, post, clipper


def silence():
    import common
    import post
    import clipper
    def _log(msg):
        return None
    common.log = _log
    post.log = _log
    clipper.log = _log
    common.notify = _log


def quiet_sleep():
    import post
    post.time.sleep = lambda *a, **k: None


class _Resp:
    def __init__(self, status, reason="error"):
        self.status = status
        self.reason = reason


class _Exec:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self.payload


class _Chunk:
    def __init__(self, codes, vid, yt, reason):
        self.codes = list(codes)
        self.vid = vid
        self.yt = yt
        self.reason = reason
        self.i = 0

    def next_chunk(self):
        code = self.codes[self.i] if self.i < len(self.codes) else self.codes[-1]
        self.i += 1
        self.yt.chunk_calls += 1
        if int(code) == 200:
            self.yt.accepted.append(self.vid)
            return None, {"id": self.vid}
        from googleapiclient.errors import HttpError
        body = json.dumps({"error": {"errors": [{"reason": self.reason}]}}).encode()
        raise HttpError(_Resp(int(code)), body)


class _Videos:
    def __init__(self, yt):
        self.yt = yt

    def insert(self, part=None, body=None, media_body=None):
        self.yt.bodies.append(body)
        if self.yt.script_queue:
            codes, reason = self.yt.script_queue.pop(0)
        else:
            codes, reason = [200], "backendError"
        vid = f"vid{len(self.yt.bodies)}"
        self.yt.known[vid] = body
        return _Chunk(codes, vid, self.yt, reason)

    def list(self, part=None, id=None, maxResults=None):
        ids = [x for x in (id or "").split(",") if x]
        items = []
        for i in ids:
            if i not in self.yt.known and i not in self.yt.processing:
                continue
            regions = list(self.yt.blocked_regions.get(i, []))
            items.append({
                "id": i,
                "processingDetails": {"processingStatus": self.yt.processing.get(i, "processing")},
                "contentDetails": {"regionRestriction": {"blocked": regions}},
                "status": {"privacyStatus": "private", "embeddable": True, "license": "youtube",
                           "publicStatsViewable": True},
                "statistics": {"viewCount": "1", "likeCount": "0", "commentCount": "0"},
            })
        return _Exec({"items": items})

    def update(self, part=None, body=None):
        self.yt.updates.append(body)
        return _Exec({})

    def delete(self, **kwargs):
        self.yt.deletes.append(kwargs)
        return _Exec({})


class _Thumbs:
    def __init__(self, yt):
        self.yt = yt

    def set(self, videoId=None, media_body=None):
        self.yt.thumb_attempts += 1
        if self.yt.thumb_http:
            from googleapiclient.errors import HttpError
            raise HttpError(_Resp(int(self.yt.thumb_http)), b'{"error":{"errors":[{"reason":"forbidden"}]}}')
        self.yt.thumb_sets.append(videoId)
        return _Exec({})


class FakeYT:
    """Records uploads, claim updates, and thumbnail calls. No network."""

    def __init__(self):
        self.bodies = []
        self.accepted = []
        self.updates = []
        self.deletes = []
        self.thumb_sets = []
        self.thumb_attempts = 0
        self.known = {}
        self.processing = {}
        self.blocked_regions = {}
        self.script_queue = []
        self.chunk_calls = 0
        self.thumb_http = None

    def videos(self):
        return _Videos(self)

    def thumbnails(self):
        return _Thumbs(self)


def render_sample(path, seconds=6, silent=False, size="320x180", audio=True):
    if audio:
        af = "anullsrc=r=48000:cl=mono" if silent else "sine=frequency=440:sample_rate=48000"
        cmd = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s={size}:r=8",
               "-f", "lavfi", "-i", af, "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path]
    else:
        cmd = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s={size}:r=8",
               "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
               "-an", path]
    subprocess.run(cmd, check=True)


def touch_ready(home, names):
    for n in names:
        with open(os.path.join(home, "ready", n + ".mp4"), "wb") as f:
            f.write(b"\x00" * 2048)


def file_sig(path):
    if not os.path.exists(path):
        return None
    st = os.stat(path)
    with open(path, "rb") as f:
        data = f.read()
    return (st.st_size, data)


def inbox_sigs(home):
    out = {}
    root = os.path.join(home, "inbox")
    for dirpath, _, files in os.walk(root):
        for fn in files:
            p = os.path.join(dirpath, fn)
            out[os.path.relpath(p, home)] = file_sig(p)
    return out
