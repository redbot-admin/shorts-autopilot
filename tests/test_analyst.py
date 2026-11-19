"""Checks the analyst (analyst.py) and the A/B arm picker and action-following crop in clipper.py on made-up data.
No network, no YouTube.   python -m pytest -q tests/test_analyst.py   (or run the file directly)"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import analyst  # noqa: E402


def test_judge():
    few = analyst.judge({"a": [100] * 5, "b": [1000] * 9})
    assert few["state"] == "collecting" and few["shares"] == {"a": 0.5, "b": 0.5}, few
    clear = analyst.judge({"blur": [20, 30, 25, 40, 10, 35, 22, 28, 31, 19, 26, 33, 24, 21, 30, 27],
                           "fill": [300, 250, 400, 280, 350, 310, 290, 260, 330, 380, 270, 320, 300, 340, 360, 295]})
    assert clear["state"] == "winner" and clear["best"] == "fill", clear
    assert abs(sum(clear["shares"].values()) - 1) < 0.01 and clear["shares"]["blur"] >= analyst.FLOOR - 1e-9, clear
    noise = analyst.judge({"on": [100, 300, 50, 200, 120, 90, 400], "off": [110, 280, 60, 210, 100, 95, 380]})
    assert noise["state"] in ("no clear winner yet", "leaning") and max(noise["shares"].values()) < 0.85, noise


def test_views_at():
    t0 = dt.datetime(2026, 11, 1, 12, tzinfo=dt.timezone.utc)
    rd = [[(t0 + dt.timedelta(hours=45)).isoformat(), 900], [(t0 + dt.timedelta(hours=51)).isoformat(), 1500]]
    assert round(analyst.views_at(rd, t0, 48)) == 1200
    assert analyst.views_at(rd[1:], t0, 48) is None          # no reading before 48 h: not guessed


def _rows():
    now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)
    rows = []
    for i in range(24):
        arm = ["blur", "zoom", "fill"][i % 3]
        v = {"blur": 40, "zoom": 400, "fill": 900}[arm] + i
        slot = now - dt.timedelta(hours=60 + i)
        rows.append({"name": f"T{i:02d}", "id": f"v{i}", "title": f"Short {i}", "slot": slot.isoformat(), "age_h": 60 + i,
                     "v24": v // 2, "v48": v, "views_now": v * 2, "avp": 90.0 if arm != "blur" else 30.0,
                     "engaged": v // 2, "a_views": v, "subs": 0, "shares": 0, "tests": {"layout": arm},
                     "feat": {"layout": arm, "kind": "stands" if i % 2 else "creator"}})
    rows.sort(key=lambda r: r["slot"])
    return rows, now


def test_channel_read():
    rows, now = _rows()
    tests = {"layout": {"arms": ["blur", "zoom", "fill"], "about": {}, "controlled": True}}
    rep, lev = analyst.channel_read(rows, tests, {}, {}, ["market line"], ["needs line"], now)
    assert lev["layout"]["best"] == "fill" and lev["layout"]["shares"]["fill"] > lev["layout"]["shares"]["blur"], lev
    assert all(s >= analyst.FLOOR - 1e-9 for s in lev["layout"]["shares"].values())
    titles = [s["title"] for s in rep["sections"]]
    assert titles[:2] == ["What the numbers say", "Why (my read)"] and "Needs you" in titles, titles
    assert any("layout" in it["text"].lower() and "->" in it["text"] for s in rep["sections"] if s["title"] == "What I changed"
               for it in s["items"]), rep["sections"]
    why = [it["text"] for s in rep["sections"] if s["title"] == "Why (my read)" for it in s["items"]]
    assert any("people left early" in w for w in why), why        # blur Shorts: few views and watched badly
    assert chr(0x2014) not in json.dumps(rep, ensure_ascii=False)          # plain punctuation in the report


def test_why_short():
    r = {"v48": 30, "avp": 95.0}
    assert "showed it to few people" in analyst.why_short(r, 600, 80.0)
    r = {"v48": 30, "avp": 20.0}
    assert "people left early" in analyst.why_short(r, 600, 80.0)
    assert analyst.why_short({"v48": 500, "avp": 80.0}, 600, 80.0) is None   # ordinary Short: no story


def _clipper_env(tmp, shares=None):
    for d in ("data/manifests", "ready", "logs", "posted", "secrets", "library"):
        os.makedirs(os.path.join(tmp, *d.split("/")), exist_ok=True)
    cfg = json.load(open(os.path.join(ROOT, "channels", "example", "config.json")))
    cfg["make"]["tests"]["hook"]["enabled"] = True
    json.dump(cfg, open(os.path.join(tmp, "config.json"), "w"))
    if shares:
        json.dump({"layout": {"shares": shares}}, open(os.path.join(tmp, "data", "levers.json"), "w"))
    return dict(os.environ, CHANNEL_HOME=tmp)


def _run(env, code):
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_pick_arm():
    tmp = tempfile.mkdtemp()
    try:
        env = _clipper_env(tmp, {"blur": 0.15, "zoom": 0.15, "fill": 0.7})
        res = _run(env, "import json, clipper\n"
                        "L = [clipper.pick_arm('layout', f'SH_2026-12-01_{i:03d}') for i in range(600)]\n"
                        "H = [clipper.pick_arm('hook', f'SH_2026-12-01_{i:03d}') for i in range(600)]\n"
                        "again = clipper.pick_arm('layout', 'SH_2026-12-01_007') == L[7]\n"
                        "print(json.dumps({'L': L, 'H': H, 'again': again}))")
        L, H = res["L"], res["H"]
        assert res["again"]                                                  # same Short, same arm (remake)
        assert 0.6 < L.count("fill") / 600 < 0.8 and L.count("blur") > 50, (L.count("fill"), L.count("blur"))
        assert 0.4 < H.count("on") / 600 < 0.6                               # no levers.json entry: even split
        both = sum(1 for a, b in zip(L, H) if a == "fill" and b == "on") / 600
        assert abs(both - (L.count("fill") / 600) * (H.count("on") / 600)) < 0.06   # drawn independently
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _eval_x(expr, t):
    py = expr.replace("if(", "_if(").replace("lt(", "_lt(")
    return eval(py, {"_if": lambda c, a, b: a if c else b, "_lt": lambda a, b: a < b, "t": t})


def test_x_expr_and_track():
    tmp = tempfile.mkdtemp()
    try:
        env = _clipper_env(tmp)
        res = _run(env, "import json, clipper\nprint(json.dumps(clipper.x_expr([(0, 100), (1, 300), (2, 300), (3, 0)])))")
        assert abs(_eval_x(res, 0.5) - 200) < 0.01 and abs(_eval_x(res, 2.5) - 150) < 0.01 and _eval_x(res, 9) == 0
        ff = shutil.which("ffmpeg")
        if not ff:
            print("  (no ffmpeg: track_crop not checked)")
            return
        src = os.path.join(tmp, "box.mp4")     # a white box moving left to right on black, 1280x720, 6 s
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=1280x720:d=6:r=25", "-f", "lavfi",
                        "-i", "color=c=white:s=80x80:d=6:r=25", "-filter_complex", "[0][1]overlay=x='100+t*170':y=300",
                        src], check=True)
        pts = _run(env, f"import json, clipper\npts, cw = clipper.track_crop({src!r}, 0, 6, 9/16)\nprint(json.dumps([pts, cw]))")
        xs = [x for _, x in pts[0]]
        assert pts[1] == 404 and xs[-1] > xs[2] + 150, xs                    # the crop moves right with the box
        assert min(xs) >= 0 and max(xs) <= 1280 - 404
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_") and callable(f):
            f()
            print("ok", name)
