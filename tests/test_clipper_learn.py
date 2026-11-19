"""The daily study (clipper.cmd_learn) and the type mixer, on made-up data. No network, no YouTube.
    python -m pytest -q tests/        (or run this file directly)"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _channel(tmp):
    os.makedirs(os.path.join(tmp, "data", "manifests"))
    for d in ("ready", "logs", "posted", "secrets", "library"):
        os.makedirs(os.path.join(tmp, d))
    cfg = json.load(open(os.path.join(ROOT, "channels", "example", "config.json")))
    cfg["inbox"]["enabled"] = False
    cfg["find"]["enabled"] = True
    cfg["find"]["types"] = {"stands": ["q-stands"], "creator": ["q-creator"]}
    cfg["find"]["learn_word"] = "football"
    json.dump(cfg, open(os.path.join(tmp, "config.json"), "w"))
    now = dt.datetime.now().astimezone()
    led, hist = [], {}
    # 12 Shorts, 3 days old: stands do ~1000 views at 48 h, creator ~200; one creator breakout at 5000
    for i in range(12):
        style = "stands" if i % 2 == 0 else "creator"
        v48 = 1000 + i if style == "stands" else 200 + i
        if i == 11:
            v48 = 5000
        name, vid = f"SH_T_{i:02d}", f"vid{i:02d}"
        slot = now - dt.timedelta(hours=72)
        led.append({"name": name, "video_id": vid, "slot": slot.isoformat(timespec="minutes"), "title": name})
        hist[vid] = [{"t": (slot + dt.timedelta(hours=24)).isoformat(timespec="minutes"), "views": v48 // 2, "likes": 0, "comments": 0},
                     {"t": (slot + dt.timedelta(hours=72)).isoformat(timespec="minutes"), "views": v48 * 2 - v48 // 2, "likes": 0, "comments": 0}]
        json.dump({"style": style, "hook": "x" if i % 3 else None, "layout": "horizontal over blur",
                   "captions": {"words": 0}, "query": "q-" + style, "credit": {"channel": f"Creator{i}"}, "seconds": 20},
                  open(os.path.join(tmp, "data", "manifests", name + ".json"), "w"))
    json.dump(led, open(os.path.join(tmp, "data", "posted.json"), "w"))
    json.dump(hist, open(os.path.join(tmp, "data", "stats_history.json"), "w"))


def test_learn_and_mix():
    tmp = tempfile.mkdtemp()
    try:
        _channel(tmp)
        code = ("import json, clipper\n"
                "o = clipper.cmd_learn()\n"
                "mix = clipper.weighted_interleave({'stands': list('SSSSSSSSSS'), 'creator': list('cccccccccc')}, o['shares'])[:10]\n"
                "print(json.dumps({'o': o, 'mix': ''.join(mix)}))")
        env = dict(os.environ, CHANNEL_HOME=tmp)
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        res = json.loads(r.stdout.strip().splitlines()[-1])
        o, mix = res["o"], res["mix"]
        assert o["n_scored"] == 12
        st = {g["style"]: g for g in o["by_style"]}
        assert 990 <= st["stands"]["median_views_48h"] <= 1010, st      # 48 h value interpolated between snapshots
        assert o["shares"]["stands"] > o["shares"]["creator"] >= 0.15  # better kind gets more, the other keeps a floor
        assert mix.count("S") > mix.count("c") >= 1, mix
        assert o["breakouts"] and o["breakouts"][0]["name"] == "SH_T_11"
        assert any("Creator11" in q for q in o["extra_queries"].get("creator", []))
        assert any(n.startswith("Breakout") for n in o["notes"])
    finally:
        shutil.rmtree(tmp)


def test_interleave_equal():
    code = ("import json, clipper\n"
            "print(json.dumps(clipper.weighted_interleave({'a': [1, 2, 3], 'b': [4, 5, 6]})))")
    env = dict(os.environ, CHANNEL_HOME=os.path.join(ROOT, "channels", "example"))
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == [1, 4, 2, 5, 3, 6]


def test_views_at_interpolates():
    sys.path.insert(0, ROOT)
    from common import views_at
    slot = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    snaps = [{"t": "2026-01-02T12:00+00:00", "views": 100}, {"t": "2026-01-04T12:00+00:00", "views": 300}]
    assert round(views_at(snaps, slot, 48)) == 200          # halfway between 24 h and 72 h
    assert views_at(snaps[:1], slot, 48) is None            # nothing after 48 h yet


if __name__ == "__main__":
    test_learn_and_mix()
    test_interleave_equal()
    test_views_at_interpolates()
    print("all passed")
