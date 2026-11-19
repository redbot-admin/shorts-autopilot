"""Own footage end to end, offline: a video dropped in inbox/ is ingested, cut into a 1080x1920 Short with sound,
and lands in post.py's plan with its title. A silent file is refused before upload. Needs ffmpeg (skipped without).
No network, no YouTube."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")


def _video(path, seconds=8, silent=False, size="1280x720"):
    audio = "anullsrc=r=48000:cl=stereo" if silent else "sine=frequency=440:sample_rate=48000"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                    "-f", "lavfi", "-i", audio, "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", path], check=True)


def _channel(tmp):
    cfg = json.load(open(os.path.join(ROOT, "channels", "example", "config.json")))
    cfg["make"]["length_test"]["enabled"] = False
    cfg["post"].update(enabled=True, per_day=2, times=["12:00", "19:00"], horizon_hours=120, lead_minutes=0)
    json.dump(cfg, open(os.path.join(tmp, "config.json"), "w"))
    os.makedirs(os.path.join(tmp, "inbox"))
    _video(os.path.join(tmp, "inbox", "my_first_clip.mp4"))
    with open(os.path.join(tmp, "inbox", "my_first_clip.txt"), "w") as f:
        f.write("Sunset over the bay\n")


def _run(tmp, code):
    env = dict(os.environ, CHANNEL_HOME=tmp)
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_inbox_to_plan():
    tmp = tempfile.mkdtemp()
    try:
        _channel(tmp)
        out = _run(tmp, "import json, datetime as dt, clipper, post\n"
                        "n_in = clipper.cmd_ingest()\n"
                        "n_made = clipper.cmd_make(5)\n"
                        "plan = post._plan(dt.datetime.now().astimezone())\n"
                        "ready = sorted(f for f in __import__('os').listdir(clipper.p('ready')) if f.endswith('.mp4'))\n"
                        "probs = clipper.verify(clipper.p('ready', ready[0])) if ready else ['none']\n"
                        "print(json.dumps({'in': n_in, 'made': n_made, 'probs': probs, "
                        "'titles': [t for _, _, _, t, _, _ in plan], 'again': clipper.cmd_ingest()}))")
        assert out["in"] == 1 and out["made"] == 1, out
        assert out["probs"] == [], out                     # 1080x1920, 5-60 s, has real sound
        assert out["titles"] == ["Sunset over the bay"], out
        assert out["again"] == 0                           # the same file is never ingested twice
        assert os.path.exists(os.path.join(tmp, "inbox", "my_first_clip.mp4"))   # inbox is never touched
    finally:
        shutil.rmtree(tmp)


def test_silent_file_refused():
    tmp = tempfile.mkdtemp()
    try:
        _channel(tmp)
        loud, quiet = os.path.join(tmp, "loud.mp4"), os.path.join(tmp, "quiet.mp4")
        _video(loud, 6)
        _video(quiet, 6, silent=True)
        out = _run(tmp, "import json, post\n"
                        f"print(json.dumps([post.sound_problem({loud!r}), post.sound_problem({quiet!r})]))")
        assert out[0] is None, out
        assert out[1] and "silent" in out[1], out
    finally:
        shutil.rmtree(tmp)


def test_slots_follow_horizon():
    tmp = tempfile.mkdtemp()
    try:
        _channel(tmp)
        out = _run(tmp, "import json, datetime as dt, post\n"
                        "now = dt.datetime(2026, 3, 2, 8, 0).astimezone()\n"
                        "print(json.dumps([s.isoformat() for s in post._slots(now)]))")
        assert len(out) == 10, out        # 2 a day for 5 days (120 h ahead)
        assert out[0].startswith("2026-03-02T12:00")
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
