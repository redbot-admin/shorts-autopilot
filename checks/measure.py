"""Run every invariant against the current pipeline and explore orders."""
import ast
import datetime as dt
import itertools
import json
import os
import re
import shutil
import subprocess
import traceback

import numpy as np
from hypothesis import given, settings, strategies as st

from checks import checkers
from checks.harness import (
    DELETE_RE_SRC, FFMPEG, FakeYT, ROOT, bind, file_sig, fresh_channel, inbox_sigs,
    load_example_config, render_sample, repo_path, silence, touch_ready,
)

DELETE_RE = re.compile(DELETE_RE_SRC)
S = settings(max_examples=40, deadline=None, derandomize=True)
SKIP = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}


def _guard(out, name, fn):
    try:
        fn()
    except Exception as ex:
        out.fail(name, 0, f"{type(ex).__name__}: {ex}")
        traceback.print_exc()


def _calls_in(path, fn_name):
    tree = ast.parse(open(path, encoding="utf-8").read())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == fn_name)
    names = []

    class V(ast.NodeVisitor):
        def visit_Call(self, node):
            if isinstance(node.func, ast.Name):
                names.append(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                names.append(node.func.attr)
            self.generic_visit(node)

    V().visit(fn)
    return names


def _daily_order(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    chain = next(st for st in main.body if isinstance(st, ast.If))
    while chain:
        test = chain.test
        if (isinstance(test, ast.Compare) and test.ops and isinstance(test.ops[0], ast.Eq)
                and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "daily"):
            found = []

            class V(ast.NodeVisitor):
                def visit_Call(self, node):
                    name = node.func.id if isinstance(node.func, ast.Name) else (
                        node.func.attr if isinstance(node.func, ast.Attribute) else None)
                    if name in checkers.DAILY:
                        found.append(name)
                    self.generic_visit(node)

            V().visit(ast.Module(body=list(chain.body), type_ignores=[]))
            return found
        chain = chain.orelse[0] if chain.orelse and isinstance(chain.orelse[0], ast.If) else None
    raise RuntimeError("daily branch not found")


def _login_bound(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "cmd_login")
    for sub in ast.walk(fn):
        if isinstance(sub, ast.For) and isinstance(sub.iter, ast.Call):
            func = sub.iter.func
            if isinstance(func, ast.Name) and func.id == "range" and isinstance(sub.iter.args[0], ast.Constant):
                return int(sub.iter.args[0].value)
    raise RuntimeError("cmd_login has no range(N)")


def _delete_hits(root):
    hits, nfiles = [], 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for fn in files:
            if fn.endswith((".py", ".js", ".mjs")):
                nfiles += 1
                path = os.path.join(dirpath, fn)
                text = open(path, encoding="utf-8", errors="replace").read()
                if DELETE_RE.search(text):
                    hits.append(os.path.relpath(path, root))
    return nfiles, hits


def _clock(when):
    class API:
        timedelta = dt.timedelta
        timezone = dt.timezone
        date = dt.date
        time = dt.time

        @staticmethod
        def now(tz=None):
            return when if tz is None else when.astimezone(tz)

        @staticmethod
        def fromisoformat(s):
            return dt.datetime.fromisoformat(s)

        @staticmethod
        def combine(d, t):
            return dt.datetime.combine(d, t)

    class Mod:
        datetime = API
        timedelta = dt.timedelta
        timezone = dt.timezone
        date = dt.date
        time = dt.time

    return Mod


def _wire_yt(post, yt):
    post._yt = lambda interactive=False: yt
    post._my_channel = lambda y: {"id": "CH1", "title": "Measured", "handle": "@measured"}
    post.sound_problem = lambda path: None


def _reset_disk(home, names):
    for sub in ("ready", "posted", "review"):
        path = os.path.join(home, sub)
        shutil.rmtree(path, ignore_errors=True)
        os.makedirs(path, exist_ok=True)
    led = os.path.join(home, "data", "posted.json")
    blocked = os.path.join(home, "data", "blocked.json")
    for f in (led, blocked, led + ".tmp", blocked + ".tmp"):
        if os.path.exists(f):
            os.remove(f)
    touch_ready(home, names)


def measure_static(out):
    nfiles, hits = _delete_hits(ROOT)
    if checkers.no_youtube_delete(hits):
        out.ok("no-youtube-delete", nfiles, "python and javascript files scanned")
    else:
        out.fail("no-youtube-delete", len(hits), ", ".join(hits))

    make_calls = _calls_in(repo_path("clipper.py"), "cmd_make")
    post_calls = _calls_in(repo_path("post.py"), "cmd_run") + _calls_in(repo_path("post.py"), "_cmd_run_locked")
    if checkers.both_gates(make_calls, post_calls):
        out.ok("both-sound-gates", 2, "clipper.verify in cmd_make, post.sound_problem on the upload path")
    else:
        out.fail("both-sound-gates", 0, f"make={make_calls} post={post_calls}")

    order = _daily_order(repo_path("clipper.py"))
    if checkers.daily_is(order):
        out.ok("daily-order", len(order), " ".join(order))
    else:
        out.fail("daily-order", len(order), " ".join(order))

    cfg = load_example_config()
    import post
    import clipper
    home = fresh_channel()
    common, post, clipper = bind(home)
    n = clipper.cmd_find()
    enabled = load_example_config()["find"]["enabled"]
    if checkers.finder_stays_off(enabled, n):
        out.ok("finder-default-off", n, "example config find.enabled false and cmd_find downloaded 0")
    else:
        out.fail("finder-default-off", n, f"enabled={enabled}")
    shutil.rmtree(home)

    gi = open(repo_path(".gitignore"), encoding="utf-8").read()
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    bad = [f for f in tracked if f.endswith(".pkl") or "client_secret" in f or f.startswith("secrets/") or "/secrets/" in f]
    if checkers.secrets_untracked(gi, bad):
        out.ok("secrets-untracked", len(tracked), "gitignore covers secrets, pkl, client_secret; none are tracked")
    else:
        out.fail("secrets-untracked", len(bad), ", ".join(bad) or "gitignore missing a line")

    mw = open(repo_path("web", "functions", "_middleware.js"), encoding="utf-8").read()
    ages = [int(n) for n in re.findall(r"Max-Age=(\d+)", mw)]
    comment = re.search(r"(\d+) days", mw)
    days = int(comment.group(1)) if comment else 0
    cookie_age = next((a for a in ages if a > 0), 0)
    if cookie_age and checkers.gate_max_age_is_90_days(cookie_age, days):
        out.ok("dashboard-cookie-lifetime", cookie_age, f"{days} days in the middleware comment")
    else:
        out.fail("dashboard-cookie-lifetime", cookie_age, f"comment days={days} ages={ages}")


def measure_atomic(out):
    import common
    home = fresh_channel(token=False)
    path = os.path.join(home, "data", "sample.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cases = 0
    common.save_json(path, {"v": 1})
    real = os.replace

    def boom(src, dst):
        raise RuntimeError("crash before replace")

    os.replace = boom
    try:
        try:
            common.save_json(path, {"v": 2})
        except RuntimeError:
            pass
        if json.load(open(path)) == {"v": 1} and checkers.save_leaves_whole_json(open(path).read()):
            cases += 1
    finally:
        os.replace = real
    common.save_json(path, {"v": 3})
    if json.load(open(path)) == {"v": 3}:
        cases += 1
    with open(path, "w") as f:
        f.write("{")
    if common.load_json(path, {"d": 1}) == {"d": 1}:
        cases += 1
    common.save_json(path, {"v": 4})
    with open(path + ".tmp", "w") as f:
        f.write("{partial")
    if common.load_json(path, None) == {"v": 4}:
        cases += 1
    os.remove(path + ".tmp")
    shutil.rmtree(home)
    if cases == 4:
        out.ok("atomic-json", cases, "replace crash, rewrite, corrupt file, leftover tmp")
    else:
        out.fail("atomic-json", cases, "expected 4 save_json cases")


def _samples(cache):
    os.makedirs(cache, exist_ok=True)
    specs = {
        "ok1080": dict(seconds=6, size="1080x1920", audio=True, silent=False),
        "sil1080": dict(seconds=6, size="1080x1920", audio=True, silent=True),
        "short1080": dict(seconds=3, size="1080x1920", audio=True, silent=False),
        "wide": dict(seconds=6, size="1280x720", audio=True, silent=False),
        "nosound": dict(seconds=6, size="320x180", audio=False, silent=False),
        "short": dict(seconds=4, size="320x180", audio=True, silent=False),
        "tone": dict(seconds=6, size="320x180", audio=True, silent=False),
    }
    paths = {}
    for name, kw in specs.items():
        path = os.path.join(cache, name + ".mp4")
        if not os.path.exists(path):
            render_sample(path, **kw)
        paths[name] = path
    return paths


def measure_sound(out, paths):
    import clipper
    import common
    import post
    home = fresh_channel()
    common, post, clipper = bind(home)
    real_sound = post.sound_problem
    probs = {
        "ok": clipper.verify(paths["ok1080"]),
        "silent": clipper.verify(paths["sil1080"]),
        "short": clipper.verify(paths["short1080"]),
        "wide": clipper.verify(paths["wide"]),
    }
    reasons = {
        "ok": real_sound(paths["ok1080"]),
        "silent": real_sound(paths["sil1080"]),
        "nosound": real_sound(paths["nosound"]),
    }
    held = (
        probs["ok"] == []
        and checkers.has_problem(probs["silent"], "silent")
        and checkers.has_problem(probs["short"], "length")
        and checkers.has_problem(probs["wide"], "size")
        and reasons["ok"] is None
        and checkers.silence_rejected(reasons["silent"])
        and checkers.silence_rejected(reasons["nosound"])
    )
    n = 7
    if held:
        out.ok("sound-and-shape", n, "verify and sound_problem on tone, silence, short, wide, no-audio")
    else:
        out.fail("sound-and-shape", n, f"verify={probs} sound={reasons}")
    # README says ingest skips silent files. Measure a silent track separately from a missing track.
    shutil.copy(paths["tone"], os.path.join(home, "inbox", "tone.mp4"))
    shutil.copy(paths["sil1080"], os.path.join(home, "inbox", "quiet.mp4"))
    shutil.copy(paths["nosound"], os.path.join(home, "inbox", "nosound.mp4"))
    shutil.copy(paths["short"], os.path.join(home, "inbox", "short.mp4"))
    before = inbox_sigs(home)
    first = clipper.cmd_ingest()
    second = clipper.cmd_ingest()
    seen = common.load_json(clipper.SEEN, {})
    by_file = {os.path.basename(r.get("file") or ""): r for r in seen.values()}
    quiet = by_file.get("quiet.mp4", {})
    mv = common.mean_volume_db(paths["sil1080"])
    floor = clipper.MC.get("min_mean_volume_db", -50)
    nosound_ok = by_file.get("nosound.mp4", {}).get("status") == "skipped"
    short_ok = by_file.get("short.mp4", {}).get("status") == "skipped"
    tone_ok = by_file.get("tone.mp4", {}).get("status") == "downloaded"
    after = inbox_sigs(home)
    inbox_ok = checkers.inbox_unchanged(before, after)
    if nosound_ok and short_ok and tone_ok and second == 0 and inbox_ok:
        out.ok("ingest-skip-and-rerun", second, f"first pass downloaded {first}; inbox bytes unchanged; rerun added 0")
    else:
        out.fail("ingest-skip-and-rerun", second,
                 f"first={first} tone={tone_ok} nosound={nosound_ok} short={short_ok} inbox={inbox_ok} statuses={ {k: v.get('status') for k, v in by_file.items()} }")
    if quiet.get("status") == "skipped":
        out.ok("ingest-silent-track", 1, "silent track skipped at ingest")
    elif quiet.get("status") == "downloaded" and mv is not None and mv < floor:
        out.known(
            "ingest-silent-track", 1,
            f"mean volume {mv:.0f} dB is under min_mean_volume_db {floor}, but cmd_ingest "
            f"(clipper.py) only skips a missing audio stream. README says silent files are skipped at ingest. "
            f"clipper.verify and post.sound_problem still refuse it before upload.")
    else:
        out.fail("ingest-silent-track", 0, f"status={quiet.get('status')} mean={mv} floor={floor}")

    # prune leaves own footage and removes an old downloaded source
    lib = os.path.join(home, "library", "kind")
    os.makedirs(lib, exist_ok=True)
    found = os.path.join(lib, "found.mp4")
    shutil.copy(paths["tone"], found)
    old = dt.datetime.now().timestamp() - 100 * 3600
    os.utime(found, (old, old))
    seen = common.load_json(clipper.SEEN, {})
    rel = os.path.relpath(found, home)
    seen["found-1"] = {"id": "found-1", "status": "used", "own": False, "file": rel, "type": "kind"}
    common.save_json(clipper.SEEN, seen)
    inbox_before = inbox_sigs(home)
    clipper.prune_sources(72)
    found_gone = not os.path.exists(found)
    inbox_ok = checkers.inbox_unchanged(inbox_before, inbox_sigs(home))
    if found_gone and inbox_ok:
        out.ok("prune-sources-keeps-inbox", 2, "old downloaded source removed; inbox bytes unchanged")
    else:
        out.fail("prune-sources-keeps-inbox", int(found_gone) + int(inbox_ok), f"found_gone={found_gone} inbox={inbox_ok}")
    shutil.rmtree(home, ignore_errors=True)
    return real_sound


def _post_home(real_sound):
    import post
    home = fresh_channel()
    common, post, clipper = bind(home)
    post.time.sleep = lambda *a, **k: None
    when = dt.datetime.now().astimezone().replace(microsecond=0)
    post._real_dt = post.dt
    clipper._real_dt = clipper.dt
    clock = _clock(when)
    post.dt = clock
    clipper.dt = clock
    yt = FakeYT()
    _wire_yt(post, yt)
    inbox = os.path.join(home, "inbox", "keep.mp4")
    with open(inbox, "wb") as f:
        f.write(b"inbox-bytes")
    return home, common, post, clipper, yt, when, real_sound


def measure_post(out, real_sound):
    home, common, post, clipper, yt, when, real_sound = _post_home(real_sound)
    try:
        _post_body(out, home, common, post, clipper, yt, when, real_sound)
    finally:
        post.sound_problem = real_sound
        if hasattr(post, "_real_dt"):
            post.dt = post._real_dt
            clipper.dt = clipper._real_dt
        shutil.rmtree(home, ignore_errors=True)


def _post_body(out, home, common, post, clipper, yt, when, real_sound):
    # post.enabled false never calls YouTube.
    post.PC["enabled"] = False
    calls = {"n": 0}

    def counting(interactive=False):
        calls["n"] += 1
        return yt

    post._yt = counting
    uploaded = post.cmd_run()
    if checkers.posts_nothing(uploaded, calls["n"]):
        out.ok("post-disabled", uploaded, "cmd_run returned 0 and did not call YouTube")
    else:
        out.fail("post-disabled", uploaded, f"yt_calls={calls['n']}")
    post.PC["enabled"] = True
    _wire_yt(post, yt)

    # mismatched channel posts nothing
    post._my_channel = lambda y: {"id": "OTHER", "title": "Other", "handle": "@other"}
    _reset_disk(home, ["A01"])
    yt.bodies.clear()
    yt.accepted.clear()
    n = post.cmd_run()
    if n == 0 and yt.accepted == [] and not os.path.exists(post.LEDGER):
        out.ok("post-wrong-channel", n, "login channel id did not match post.channel_id")
    else:
        out.fail("post-wrong-channel", n, f"accepted={yt.accepted}")
    _wire_yt(post, yt)

    # sequential upload: private, unique slots, rerun adds 0, model matches
    _reset_disk(home, ["A01", "A02"])
    yt.bodies.clear()
    yt.accepted.clear()
    yt.deletes.clear()
    n = post.cmd_run()
    ledger = common.load_json(post.LEDGER, [])
    real_pairs = [(e["name"], e["slot"]) for e in ledger]
    rerun = post.cmd_run()
    ledger2 = common.load_json(post.LEDGER, [])
    held = (
        n == 2 and rerun == 0 and len(ledger2) == 2
        and checkers.slots_unique(ledger2)
        and checkers.uploads_private(yt.bodies)
        and checkers.at_most_one_accept(1)  # per name, checked below
        and len(yt.accepted) == 2
        and all(not os.path.exists(os.path.join(home, "ready", e["name"] + ".mp4")) for e in ledger2)
    )
    # one accept per name
    if len({e["name"] for e in ledger2}) != len(ledger2):
        held = False
    if held:
        out.ok("post-sequential", len(ledger2), "2 uploads, private+publishAt, unique slots, rerun added 0")
    else:
        out.fail("post-sequential", len(ledger2), f"n={n} rerun={rerun} bodies={len(yt.bodies)} deletes={yt.deletes}")

    _reset_disk(home, ["A01", "A02"])
    sim = []
    for slot, name, m, title, desc, var in post._plan(when):
        src = common.p("ready", name + ".mp4")
        if not os.path.exists(src):
            break
        day = common.p("posted", f"{slot:%Y-%m-%d}")
        os.makedirs(day, exist_ok=True)
        shutil.move(src, os.path.join(day, name + ".mp4"))
        sim.append({"name": name, "slot": slot.isoformat(timespec="minutes")})
        common.save_json(post.LEDGER, sim)
    sim_pairs = [(e["name"], e["slot"]) for e in sim]
    if sim_pairs == real_pairs and real_pairs:
        out.ok("post-model-matches-cmd-run", len(sim_pairs), "planned names and slots match cmd_run")
    else:
        out.fail("post-model-matches-cmd-run", len(sim_pairs), f"real={real_pairs} sim={sim_pairs}")

    # sound gate: silent file goes to review and is not inserted
    def sound(path):
        return "audio is silent (mean volume -70 dB)" if os.path.basename(path).startswith("QUIET") else None

    post.sound_problem = sound
    _reset_disk(home, ["LOUD", "QUIET"])
    yt.bodies.clear()
    yt.accepted.clear()
    n = post.cmd_run()
    led = common.load_json(post.LEDGER, [])
    quiet_reviewed = os.path.exists(os.path.join(home, "review", "QUIET.mp4"))
    if n == 1 and [e["name"] for e in led] == ["LOUD"] and quiet_reviewed and len(yt.accepted) == 1:
        out.ok("post-sound-gate", 2, "loud uploaded, silent moved to review/ with no insert")
    else:
        out.fail("post-sound-gate", n, f"ledger={[e['name'] for e in led]} reviewed={quiet_reviewed} accepted={yt.accepted}")
    post.sound_problem = lambda path: None

    # quota and upload limit stop the run and keep the rows already saved
    stops = 0
    phrases = {"quotaExceeded": "daily API quota", "uploadLimitExceeded": "upload limit"}
    for reason, phrase in phrases.items():
        _reset_disk(home, ["A01", "A02"])
        yt.bodies.clear()
        yt.accepted.clear()
        yt.script_queue = [([200], "backendError"), ([403], reason)]
        logs = []
        post.log = logs.append
        n = post.cmd_run()
        post.log = lambda msg: None
        led = common.load_json(post.LEDGER, [])
        left = os.path.exists(os.path.join(home, "ready", "A02.mp4"))
        said = any(phrase in m for m in logs)
        if n == 1 and len(led) == 1 and led[0]["name"] == "A01" and left and len(yt.accepted) == 1 and said:
            stops += 1
        else:
            out.fail("post-quota-stops", stops, f"{reason} n={n} said={said} logs={logs} ledger={led} left={left}")
            break
    else:
        out.ok("post-quota-stops", stops, "quotaExceeded and uploadLimitExceeded keep the saved row and leave the rest in ready/")
    yt.script_queue = []

    # retry bound on _upload itself
    dummy = os.path.join(home, "ready", "retry.mp4")
    os.makedirs(os.path.dirname(dummy), exist_ok=True)
    with open(dummy, "wb") as f:
        f.write(b"\x00" * 2048)
    from googleapiclient.errors import HttpError
    yt.script_queue = [([500, 500, 500, 500, 500, 500], "backendError")]
    yt.chunk_calls = 0
    yt.accepted.clear()
    raised = False
    try:
        post._upload(yt, dummy, "t", "d", when)
    except HttpError:
        raised = True
    give_up = checkers.retry_gives_up(yt.chunk_calls, raised)
    yt.script_queue = [([500, 500, 500, 500, 500, 200], "backendError")]
    yt.chunk_calls = 0
    vid = post._upload(yt, dummy, "t", "d", when)
    recovered = vid == yt.accepted[-1] and yt.chunk_calls == 6
    if give_up and recovered:
        out.ok("upload-retry-bound", 6, "6th HTTP 500 raises; 5 failures then success returns an id")
    else:
        out.fail("upload-retry-bound", yt.chunk_calls, f"give_up={give_up} recovered={recovered} raised={raised}")

    # crash after the ledger row is saved, while the file is moving: retry must not insert again
    _reset_disk(home, ["A01"])
    yt.accepted.clear()
    yt.bodies.clear()
    post.release_post_lock()
    moves = {"n": 0}
    real_move = shutil.move

    def crash_move(*a, **k):
        moves["n"] += 1
        if moves["n"] == 1:
            raise RuntimeError("crash while moving the file out of ready/")
        return real_move(*a, **k)

    shutil.move = crash_move
    try:
        try:
            post.cmd_run()
        except RuntimeError:
            pass
    finally:
        shutil.move = real_move
        post.release_post_lock()
    post.cmd_run()
    crash_accepts = len(yt.accepted)
    led = common.load_json(post.LEDGER, [])
    if checkers.at_most_one_accept(crash_accepts) and led and checkers.vid_recorded(led, yt.accepted[0]):
        out.ok("crash-after-accept-retry", crash_accepts, "id was saved before the move; retry parked the file and did not insert again")
    else:
        out.fail("crash-after-accept-retry", crash_accepts, f"ledger={led}")

    # crash after the temp ledger is on disk, before it replaces posted.json
    _reset_disk(home, ["A01"])
    yt.accepted.clear()
    replaced = {"n": 0}
    real_replace = os.replace

    def crash_replace(src, dst):
        if os.path.abspath(dst) == os.path.abspath(post.LEDGER) and replaced["n"] == 0:
            replaced["n"] += 1
            raise RuntimeError("crash before ledger replace")
        return real_replace(src, dst)

    os.replace = crash_replace
    try:
        try:
            post.cmd_run()
        except RuntimeError:
            pass
    finally:
        os.replace = real_replace
        post.release_post_lock()
    orphan = list(yt.accepted)
    touch_ready(home, ["B02"])
    post.cmd_run()
    led = common.load_json(post.LEDGER, [])
    recorded = bool(orphan) and checkers.vid_recorded(led, orphan[0])
    first = next((e for e in led if orphan and e.get("video_id") == orphan[0]), None)
    reused = bool(first) and any(e.get("slot") == first["slot"] and e.get("name") != first["name"] for e in led)
    if recorded and checkers.slots_unique(led) and not reused and replaced["n"] == 1:
        out.ok("crash-before-ledger-replace", 1, "temp ledger was adopted; the slot was not given to another Short")
    else:
        out.fail("crash-before-ledger-replace", replaced["n"], f"recorded={recorded} reused={reused} ledger={led}")

    # claims: future blocked upload leaves the ledger, stays private, slot can be reused; past upload stays
    _reset_disk(home, ["A01"])
    yt.accepted.clear()
    yt.updates.clear()
    yt.deletes.clear()
    yt.bodies.clear()
    post.cmd_run()
    led = common.load_json(post.LEDGER, [])
    future = led[0]
    past_slot = (when - dt.timedelta(days=3)).isoformat(timespec="minutes")
    led.append({"name": "OLD", "video_id": "vidold", "slot": past_slot, "title": "Old"})
    common.save_json(post.LEDGER, led)
    yt.known["vidold"] = {}
    yt.blocked_regions[future["video_id"]] = ["US", "DE"]
    # manifest so the source channel is remembered
    common.save_json(common.p("data", "manifests", future["name"] + ".json"),
                     {"credit": {"channel": "Big Creator", "url": "https://www.youtube.com/watch?v=abc"}})
    n_un = clipper.claim_check()
    led = common.load_json(post.LEDGER, [])
    blocked = common.load_json(common.p("data", "blocked.json"), [])
    local = os.path.exists(common.p("posted", future["slot"][:10], future["name"] + ".mp4"))
    claim_ok = (
        n_un == 1
        and checkers.claim_kept_private(led, blocked, yt.updates, yt.deletes, future["video_id"])
        and checkers.past_stays(led, "vidold")
        and local
        and not yt.deletes
    )
    touch_ready(home, ["C03"])
    plan = post._plan(when)
    freed = bool(plan) and plan[0][0].isoformat(timespec="minutes") == future["slot"]
    if claim_ok and freed:
        out.ok("claims-unschedule", n_un, "private, publishAt null, off the ledger, past upload kept, slot reused, no delete")
    else:
        out.fail("claims-unschedule", n_un,
                 f"led={led} blocked={blocked} updates={yt.updates} deletes={yt.deletes} local={local} freed={freed}")

    # crash between blocked.json and the ledger rewrite duplicates the blocked record
    _reset_disk(home, ["A01"])
    yt.accepted.clear()
    yt.updates.clear()
    yt.deletes.clear()
    yt.blocked_regions.clear()
    post.cmd_run()
    led = common.load_json(post.LEDGER, [])
    vid = led[0]["video_id"]
    yt.blocked_regions[vid] = ["US", "FR"]
    real_csave = clipper.save_json

    def crash_mid_claim(path, obj):
        if os.path.basename(path) == "posted.json":
            raise RuntimeError("crash after blocked.json")
        return real_csave(path, obj)

    clipper.save_json = crash_mid_claim
    try:
        clipper.claim_check()
    except RuntimeError:
        pass
    clipper.save_json = real_csave
    clipper.claim_check()
    blocked = common.load_json(common.p("data", "blocked.json"), [])
    copies = sum(1 for e in blocked if e.get("video_id") == vid)
    updates_after = len(yt.updates)
    if copies == 1 and not yt.deletes and updates_after == 1:
        out.ok("claims-crash-restart", copies, "one blocked record and one unschedule after a crash before the ledger rewrite")
    else:
        out.fail("claims-crash-restart", copies, f"deletes={yt.deletes} updates={updates_after} blocked={blocked}")

    # local prune only
    _reset_disk(home, [])
    old_dt = when - dt.timedelta(hours=100)
    young_dt = when - dt.timedelta(hours=1)
    old_s = old_dt.isoformat(timespec="minutes")
    young_s = young_dt.isoformat(timespec="minutes")
    for label, slot in (("OLD", old_s), ("NEW", young_s)):
        day = common.p("posted", slot[:10])
        os.makedirs(day, exist_ok=True)
        with open(os.path.join(day, label + ".mp4"), "wb") as f:
            f.write(b"video")
    led = [
        {"name": "OLD", "video_id": "vold", "slot": old_s, "title": "t"},
        {"name": "NEW", "video_id": "vnew", "slot": young_s, "title": "t"},
    ]
    snapshot = json.dumps(led)
    common.save_json(post.LEDGER, led)
    inbox_before = inbox_sigs(home)
    yt.deletes.clear()
    removed = post._prune_posted()
    old_gone = not os.path.exists(common.p("posted", old_s[:10], "OLD.mp4"))
    young_here = os.path.exists(common.p("posted", young_s[:10], "NEW.mp4"))
    same = json.dumps(common.load_json(post.LEDGER, [])) == snapshot
    if checkers.prune_local_only(old_gone, young_here, same, checkers.inbox_unchanged(inbox_before, inbox_sigs(home)), yt.deletes):
        out.ok("prune-posted-local-only", removed, "file older than keep_posted_video_hours removed; young file, ledger, inbox, YouTube untouched")
    else:
        out.fail("prune-posted-local-only", removed, f"old_gone={old_gone} young={young_here} ledger={same} deletes={yt.deletes}")

    # two jobs: every interleaving of plan/upload/move/save
    orders, dupes = _two_jobs(home, common, post, when)
    _reset_disk(home, ["A01"])
    yt.accepted.clear()
    post.release_post_lock()
    import threading
    boom = []

    def _parallel():
        try:
            post.cmd_run()
        except Exception as ex:
            boom.append(ex)

    threads = [threading.Thread(target=_parallel), threading.Thread(target=_parallel)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    post.release_post_lock()
    parallel_ok = not boom and len(yt.accepted) == 1 and checkers.slots_unique(common.load_json(post.LEDGER, []))
    if orders == 0 or dupes or not parallel_ok:
        out.fail("two-job-post-orders", orders, f"dupes={dupes} parallel_accepts={len(yt.accepted)} errors={boom}")
    else:
        out.ok("two-job-post-orders", orders, "lock held across plan/upload/save; a second cmd_run inserted 0")

    # next_name is shared by two makes that have not written a file yet
    a = clipper.next_name()
    b = clipper.next_name()
    if checkers.names_differ(a, b):
        out.ok("two-make-names", 2, f"{a} != {b}")
    else:
        out.fail("two-make-names", 2, f"both calls returned {a}")

    _orders(out, home, common, post, clipper, yt, when)


def _two_jobs(home, common, post, when):
    """Every interleaving of two jobs. Each job holds post.begin_post from plan through save, like cmd_run."""
    steps = ["plan", "upload", "move", "save"]
    n = len(steps)
    orders = dupes = 0
    for idxs in itertools.combinations(range(n * 2), n):
        seq = [None] * (n * 2)
        ai = bi = 0
        picked = set(idxs)
        for i in range(n * 2):
            if i in picked:
                seq[i] = ("A", steps[ai])
                ai += 1
            else:
                seq[i] = ("B", steps[bi])
                bi += 1
        _reset_disk(home, ["A01"])
        post.release_post_lock()
        jobs = {k: {"plan": None, "uploaded": False, "holding": False, "blocked": False} for k in ("A", "B")}
        accepts = 0
        try:
            for who, step in seq:
                job = jobs[who]
                if step == "plan":
                    if not post.begin_post(who):
                        job["blocked"] = True
                        continue
                    job["holding"] = True
                    job["plan"] = post._plan(when)
                elif job["blocked"] or not job["holding"]:
                    continue
                elif step == "upload":
                    plan = job.get("plan") or []
                    if not plan:
                        continue
                    slot, name, m, title, desc, var = plan[0]
                    if os.path.exists(common.p("ready", name + ".mp4")):
                        job.update(uploaded=True, item=(slot, name, title, var), vid=f"{who}{name}")
                        accepts += 1
                elif step == "move":
                    if not job.get("uploaded"):
                        continue
                    slot, name, title, var = job["item"]
                    src = common.p("ready", name + ".mp4")
                    if os.path.exists(src):
                        day = common.p("posted", f"{slot:%Y-%m-%d}")
                        os.makedirs(day, exist_ok=True)
                        shutil.move(src, os.path.join(day, name + ".mp4"))
                elif step == "save":
                    if job.get("uploaded"):
                        slot, name, title, var = job["item"]
                        iso = slot.isoformat(timespec="minutes")
                        ledger = common.load_json(post.LEDGER, [])
                        if not any(e.get("slot") == iso or e.get("name") == name for e in ledger):
                            ledger.append({"name": name, "video_id": job["vid"], "slot": iso,
                                           "title": title, "variant": var})
                            common.save_json(post.LEDGER, ledger)
                    post.end_post(who)
                    job["holding"] = False
        finally:
            for who in ("A", "B"):
                post.end_post(who)
        ledger = common.load_json(post.LEDGER, [])
        slots = [e["slot"] for e in ledger]
        if accepts > 1 or len(slots) != len(set(slots)):
            dupes += 1
        orders += 1
    post.release_post_lock()
    return orders, dupes


def _orders(out, home, common, post, clipper, yt, when):
    events = ("post", "claim", "age_prune")
    inbox_path = os.path.join(home, "inbox", "keep.mp4")
    base_inbox = file_sig(inbox_path)
    bad = []
    checks = 0
    for length in range(1, 4):
        for seq in itertools.product(events, repeat=length):
            _reset_disk(home, ["A01", "A02"])
            with open(inbox_path, "wb") as f:
                f.write(b"inbox-bytes")
            yt.accepted.clear()
            yt.bodies.clear()
            yt.updates.clear()
            yt.deletes.clear()
            yt.blocked_regions.clear()
            yt.known.clear()
            yt.script_queue.clear()
            for ev in seq:
                _apply(ev, common, post, clipper, yt, when)
                checks += 1
                led = common.load_json(post.LEDGER, [])
                ok = (
                    checkers.slots_unique(led)
                    and not yt.deletes
                    and file_sig(inbox_path) == base_inbox
                    and (checkers.uploads_private(yt.bodies) if yt.bodies else True)
                    and all(
                        u["status"].get("privacyStatus") == "private" and u["status"].get("publishAt") is None
                        for u in yt.updates)
                )
                if not ok:
                    bad.append((seq, led, yt.deletes))
                    break
    if bad:
        out.fail("post-claim-prune-orders", checks, f"first break {bad[0][0]}")
    else:
        out.ok("post-claim-prune-orders", checks, "sequences of post, claim, and age-and-prune, length 1 to 3")


def _apply(ev, common, post, clipper, yt, when):
    if ev == "post":
        post.cmd_run()
        return
    if ev == "claim":
        led = common.load_json(post.LEDGER, [])
        for e in led:
            if e.get("video_id") and dt.datetime.fromisoformat(e["slot"]) > when:
                yt.blocked_regions[e["video_id"]] = ["US", "DE"]
                yt.known.setdefault(e["video_id"], {})
        clipper.claim_check()
        return
    led = common.load_json(post.LEDGER, [])
    new = []
    for i, e in enumerate(led):
        old = when - dt.timedelta(hours=100, minutes=i)
        old_s = old.isoformat(timespec="minutes")
        src = common.p("posted", e["slot"][:10], e["name"] + ".mp4")
        e = dict(e)
        e["slot"] = old_s
        day = common.p("posted", old_s[:10])
        os.makedirs(day, exist_ok=True)
        if os.path.exists(src) and os.path.abspath(src) != os.path.abspath(os.path.join(day, e["name"] + ".mp4")):
            shutil.move(src, os.path.join(day, e["name"] + ".mp4"))
        new.append(e)
    if new:
        common.save_json(post.LEDGER, new)
    post._prune_posted()


def measure_thumbs(out):
    import common
    import post
    home = fresh_channel()
    common, post, clipper = bind(home)
    post.time.sleep = lambda *a, **k: None
    post.PC["thumbnails"] = True
    cover = os.path.join(home, "cover.jpg")
    mismatches = []
    seen = 0
    statuses = (None, "processing", "succeeded", "failed", "rejected", "terminated")
    https = (None, 403, 500)
    for status, http, exists in itertools.product(statuses, https, (False, True)):
        yt = FakeYT()
        yt.thumb_http = http
        post._yt = lambda interactive=False, yt=yt: yt
        if exists:
            with open(cover, "wb") as f:
                f.write(b"\xff\xd8")
        elif os.path.exists(cover):
            os.remove(cover)
        vid = "vthumb"
        if status is not None:
            yt.processing[vid] = status
            yt.known[vid] = {}
        common.save_json(post.LEDGER, [{
            "name": "TH", "video_id": vid, "slot": "2026-12-20T12:00+00:00", "thumb_path": cover,
        }])
        post.cmd_thumbs(0)
        mid = common.load_json(post.LEDGER, [])[0]
        attempts_after_first = yt.thumb_attempts
        post.cmd_thumbs(0)
        end = common.load_json(post.LEDGER, [])[0]
        retry_attempts = yt.thumb_attempts - attempts_after_first
        seen += 2
        exp = _thumb_expect(status, http, exists)
        got_thumb = mid.get("thumb")
        if exp["prefix"]:
            thumb_ok = isinstance(got_thumb, str) and got_thumb.startswith(exp["prefix"])
        else:
            thumb_ok = got_thumb == exp["thumb"]
        retry_ok = retry_attempts == exp["retry"]
        delete_ok = yt.deletes == []
        terminal_ok = (end.get("thumb") == got_thumb) if exp["thumb"] or exp["prefix"] else True
        if not (thumb_ok and retry_ok and delete_ok and terminal_ok):
            mismatches.append((status, http, exists, got_thumb, retry_attempts, exp))
        if status == "succeeded" and exists and http == 403:
            if not checkers.thumb_403_not_retried(got_thumb, retry_attempts):
                mismatches.append(("403-checker", got_thumb, retry_attempts))
    shutil.rmtree(home, ignore_errors=True)
    if mismatches:
        out.fail("thumbnail-states", seen, str(mismatches[:2]))
    else:
        out.ok("thumbnail-states", seen, "status × http × file, then a retry; 403 is not retried; no delete")


def _thumb_expect(status, http, exists):
    if status in ("failed", "rejected", "terminated"):
        return {"thumb": f"skipped: processing {status}", "prefix": None, "retry": 0}
    if status == "succeeded" and not exists:
        return {"thumb": "no thumbnail file", "prefix": None, "retry": 0}
    if status == "succeeded" and exists and http is None:
        return {"thumb": None, "prefix": "set ", "retry": 0}
    if status == "succeeded" and exists and http == 403:
        return {"thumb": "refused 403", "prefix": None, "retry": 0}
    if status == "succeeded" and exists and http == 500:
        return {"thumb": None, "prefix": None, "retry": 1}
    return {"thumb": None, "prefix": None, "retry": 0}


def measure_learn(out):
    import clipper
    import common

    def patch(cfg):
        cfg["inbox"]["enabled"] = False
        cfg["find"]["enabled"] = True
        cfg["find"]["types"] = {"stands": ["q-stands"], "creator": ["q-creator"]}
        cfg["make"]["length_test"]["enabled"] = False
        cfg["post"]["enabled"] = False

    def write(home, n):
        now = dt.datetime.now().astimezone()
        os.makedirs(os.path.join(home, "data", "manifests"), exist_ok=True)
        led, hist = [], {}
        for i in range(n):
            style = "stands" if i % 2 == 0 else "creator"
            v48 = 1000 + i if style == "stands" else 200 + i
            name, vid = f"SH_T_{i:02d}", f"vid{i:02d}"
            slot = now - dt.timedelta(hours=72)
            led.append({"name": name, "video_id": vid, "slot": slot.isoformat(timespec="minutes"), "title": name})
            hist[vid] = [
                {"t": (slot + dt.timedelta(hours=24)).isoformat(timespec="minutes"), "views": v48 // 2, "likes": 0, "comments": 0},
                {"t": (slot + dt.timedelta(hours=72)).isoformat(timespec="minutes"), "views": v48 * 2 - v48 // 2, "likes": 0, "comments": 0},
            ]
            with open(os.path.join(home, "data", "manifests", name + ".json"), "w") as f:
                json.dump({"style": style, "hook": None, "layout": "horizontal over blur",
                           "captions": {"words": 0}, "query": "q-" + style, "seconds": 20}, f)
        with open(os.path.join(home, "data", "posted.json"), "w") as f:
            json.dump(led, f)
        with open(os.path.join(home, "data", "stats_history.json"), "w") as f:
            json.dump(hist, f)

    home = fresh_channel(patch, token=False)
    # remove the token fresh_channel may skip; token=False
    common, post, clipper = bind(home)
    write(home, 4)
    early = clipper.cmd_learn()
    early_ok = checkers.learn_shares_hold(early["shares"], len(early["shares"]), early["n_scored"])
    write(home, 12)
    trained = clipper.cmd_learn()
    again = clipper.cmd_learn()
    trained_ok = checkers.learn_shares_hold(trained["shares"], len(trained["shares"]), trained["n_scored"])
    same = trained["shares"] == again["shares"]
    stands_ahead = trained["shares"].get("stands", 0) > trained["shares"].get("creator", 1)
    if early_ok and trained_ok and same and stands_ahead and early["n_scored"] == 4 and trained["n_scored"] == 12:
        out.ok("learn-shares", trained["n_scored"],
               f"4 scored stays even {early['shares']}; 12 scored respects the floor {trained['shares']}; rerun identical")
    else:
        out.fail("learn-shares", trained.get("n_scored", 0),
                 f"early={early.get('shares')} trained={trained.get('shares')} again={again.get('shares')} "
                 f"flags={early_ok, trained_ok, same, stands_ahead}")
    shutil.rmtree(home, ignore_errors=True)


def measure_props(out):
    import analyst
    import clipper
    import common
    import post
    home = fresh_channel()
    common, post, clipper = bind(home)
    ran = {"judge": 0, "views": 0, "clip": 0, "mix": 0, "title": 0}
    real_loudness = clipper.loudness

    @given(st.lists(
        st.lists(st.integers(min_value=0, max_value=5000), min_size=0, max_size=18),
        min_size=1, max_size=4,
    ))
    @S
    def prop_judge(groups):
        ran["judge"] += 1
        named = {f"a{i}": g for i, g in enumerate(groups)}
        result = analyst.judge(named, seed=0, B=200)
        assert checkers.shares_respect_floor(result, analyst.FLOOR)
        if len(named) >= 2 and min(len(v) for v in named.values()) < analyst.N_LEAN:
            assert result["state"] == "collecting"
        if result["state"] == "winner":
            assert min(len(v) for v in named.values()) >= analyst.N_WIN
            assert result["p_best"][result["best"]] >= analyst.P_WIN
        assert abs(sum(result["shares"].values()) - 1) < 0.02 or result["state"] in ("collecting", "one arm")

    @given(st.lists(
        st.tuples(st.integers(min_value=-5, max_value=90), st.integers(min_value=0, max_value=1_000_000)),
        min_size=1, max_size=6, unique_by=lambda pair: pair[0],
    ))
    @S
    def prop_views(pairs):
        ran["views"] += 1
        slot = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
        snaps = [{"t": (slot + dt.timedelta(hours=h)).isoformat(), "views": v} for h, v in pairs]
        got = common.views_at(list(reversed(snaps)), slot, 48)
        after = sorted((h, v) for h, v in pairs if h >= 48)
        before = sorted((h, v) for h, v in pairs if h < 48)
        if not after:
            assert checkers.unscored_is_none(got)
        elif before:
            va, vb = before[-1][1], after[0][1]
            assert min(va, vb) - 1e-6 <= got <= max(va, vb) + 1e-6

    @given(
        st.floats(min_value=0.5, max_value=160, allow_nan=False, allow_infinity=False),
        st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    )
    @S
    def prop_clip(dur, frac):
        ran["clip"] += 1
        step = 0.25
        n = max(1, int(dur / step))
        db = np.full(n, -50.0)
        i = min(n - 1, int(dur * frac / step))
        db[max(0, i - 1):i + 2] = -8.0

        def fake(path, step=0.25):
            return db

        clipper.loudness = fake
        try:
            a, b, peak = clipper.pick_moment("clip", dur)
            mx = clipper.MC.get("max_s", 58)
            assert checkers.clip_in_bounds(a, b, dur, mx)
        finally:
            clipper.loudness = real_loudness

    @given(
        st.integers(min_value=1, max_value=4),
        st.lists(st.floats(min_value=0.05, max_value=1.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=4),
    )
    @S
    def prop_mix(n_types, weights):
        ran["mix"] += 1
        n_types = min(n_types, len(weights))
        keys = [f"t{i}" for i in range(n_types)]
        shares = {k: weights[i] for i, k in enumerate(keys)}
        groups = {k: [f"{k}-{i}" for i in range(40)] for k in keys}
        take = 20
        out_items = clipper.weighted_interleave(groups, shares)[:take]
        counts = {k: sum(1 for x in out_items if x.startswith(k + "-")) for k in keys}
        assert checkers.mix_on_share(counts, shares, take)

    @given(st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=0, max_size=140))
    @S
    def prop_title(text):
        ran["title"] += 1
        post.PC["titles"] = [text]
        post.PC["titles_from_manifest"] = False
        post.PC["variants"] = []
        post.PC["credit_line"] = False
        title, desc, var = post._title_desc(0, {}, None)
        assert checkers.title_is_owners(title, text)
        assert len(desc) <= 5000
        assert var == "A"

    prop_judge()
    prop_views()
    prop_clip()
    prop_mix()
    prop_title()
    out.ok("judge-shares", ran["judge"], f"floor {__import__('analyst').FLOOR}, collecting under N_LEAN, winner only at N_WIN and P_WIN")
    out.ok("views-at", ran["views"], "None with no later snapshot; otherwise between the bracketing readings")
    out.ok("pick-moment-bounds", ran["clip"], f"end-start stays within make.max_s {clipper.MC.get('max_s', 58)}")
    out.ok("interleave-shares", ran["mix"], "each prefix stays within one item of its share")
    out.ok("titles-from-owner", ran["title"], "title is the configured string truncated at 100, description at 5000")

    # pick_arm: same name returns the same arm; two levers are not one sequence
    def arm_patch(cfg):
        cfg["make"]["tests"]["layout"]["enabled"] = True
        cfg["make"]["tests"]["layout"]["arms"] = {"blur": "b", "zoom": "z"}
        cfg["make"]["tests"]["hook"]["enabled"] = True

    arm_home = fresh_channel(arm_patch)
    common, post, clipper = bind(arm_home)
    common.save_json(common.p("data", "levers.json"), {
        "layout": {"shares": {"blur": 0.15, "zoom": 0.85}},
        "hook": {"shares": {"on": 0.5, "off": 0.5}},
    })
    names = [f"SH_2026-12-15_{i:03d}" for i in range(120)]
    layout = [clipper.pick_arm("layout", n) for n in names]
    again = [clipper.pick_arm("layout", n) for n in names]
    hook = [clipper.pick_arm("hook", n) for n in names]
    replay = layout == again
    no_fill = "fill" not in layout
    zoom_leads = layout.count("zoom") > layout.count("blur") > 0
    not_locked = not all((a == "zoom") == (b == "on") for a, b in zip(layout, hook))
    if replay and no_fill and zoom_leads and not_locked:
        out.ok("pick-arm", len(names), "replay matches; weights kept; hook is a separate draw")
    else:
        out.fail("pick-arm", len(names), f"replay={replay} zoom={layout.count('zoom')} blur={layout.count('blur')} locked={not not_locked}")
    shutil.rmtree(home, ignore_errors=True)
    shutil.rmtree(arm_home, ignore_errors=True)

    # credit line keeps the owner's url and does not replace the title
    home = fresh_channel()
    common, post, clipper = bind(home)
    post.PC["titles_from_manifest"] = True
    post.PC["credit_line"] = True
    title, desc, var = post._title_desc(0, {"title": "Sunset over the bay", "credit": {"channel": "Ada", "url": "https://www.youtube.com/watch?v=abc"}}, None)
    if title == "Sunset over the bay" and "https://www.youtube.com/watch?v=abc" in desc:
        out.ok("title-and-credit", 1, "manifest title kept; credit url appended")
    else:
        out.fail("title-and-credit", 0, f"title={title!r} desc={desc!r}")
    shutil.rmtree(home, ignore_errors=True)


def measure_login(out):
    import post
    home = fresh_channel()
    common, post, clipper = bind(home)
    bound = _login_bound(repo_path("post.py"))
    want = "CHRIGHT"
    post.PC["channel_id"] = want
    bad = 0
    explored = 0
    for mask in range(2 ** bound):
        explored += 1
        picks = ["CHRIGHT" if mask & (1 << i) else "WRONG" for i in range(bound)]
        state = {"n": 0}

        def fake_yt(interactive=False, state=state):
            with open(post.TOKEN, "wb") as f:
                f.write(b"tok")
            return object()

        def fake_ch(yt, picks=picks, state=state):
            i = state["n"]
            state["n"] += 1
            cid = picks[i]
            return {"id": cid, "title": "T", "handle": "@t"}

        post._yt = fake_yt
        post._my_channel = fake_ch
        for f in (post.TOKEN, post.CHANNEL):
            if os.path.exists(f):
                os.remove(f)
        with open(os.devnull, "w") as devnull:
            import contextlib
            with contextlib.redirect_stdout(devnull):
                post.cmd_login()
        saved = common.load_json(post.CHANNEL, None) if os.path.exists(post.CHANNEL) else None
        saved_id = saved.get("id") if isinstance(saved, dict) else None
        first = next((i for i, p in enumerate(picks) if p == "CHRIGHT"), None)
        attempts = state["n"]
        if first is None:
            ok = saved_id is None and attempts == bound and not os.path.exists(post.TOKEN)
        else:
            ok = saved_id == want and attempts == first + 1 and os.path.exists(post.TOKEN)
        if not ok or not checkers.login_saved_only_match(saved_id, want, attempts, bound):
            bad += 1
            out.fail("login-channel-match", explored, f"mask={mask} saved={saved_id} attempts={attempts}")
            break
    if bad == 0:
        out.ok("login-channel-match", explored, f"every wrong/right sequence up to the source bound {bound}; a mismatch is not saved")
    shutil.rmtree(home, ignore_errors=True)


def measure_gate(out):
    script = repo_path("checks", "dashboard_gate.mjs")
    r = subprocess.run(["node", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        out.fail("dashboard-gate", 0, (r.stderr or r.stdout)[-500])
        return
    data = json.loads(r.stdout)
    cases = {c["name"]: c for c in data["cases"]}
    checks = []

    def need(name, pred):
        checks.append(pred)
        if not pred:
            raise AssertionError(f"{name}: {cases.get(name)}")

    need("no-secrets", cases["no-secrets"]["status"] == 503)
    need("secret-only", cases["secret-only"]["status"] == 503)
    need("robots", cases["robots-without-cookie"]["hits"] == 1)
    need("logged-out", cases["logged-out"]["hits"] == 0 and cases["logged-out"]["form"])
    need("bad", checkers.bad_password_rejected(cases["bad-password"]["status"], cases["bad-password"]["cookie"]))
    good = cases["good-password"]
    need("good", good["status"] == 303 and good["cookie"] and "Max-Age=7776000" in good["cookie"])
    need("replay", cases["cookie-replay"]["hits"] == 1 and cases["cookie-replay-2"]["hits"] == 1)
    need("tamper", cases["tampered-cookie"]["hits"] == 0 and cases["tampered-cookie"]["form"])
    need("logout", cases["logout"]["status"] == 303 and "Max-Age=0" in (cases["logout"]["cookie"] or ""))
    need("after", cases["after-logout"]["hits"] == 0)
    need("again", cases["login-again"]["status"] == 303)
    n = len(checks) + data["edges"]
    if all(checks):
        out.ok("dashboard-gate", n, f"{len(checks)} request checks plus {data['edges']} edges over {data['states']} cookie states")
    else:
        out.fail("dashboard-gate", n, "a request check failed")


def run(out):
    if not shutil.which("ffmpeg"):
        out.fail("ffmpeg", 0, f"not on PATH ({FFMPEG})")
        return
    silence()
    _guard(out, "static", lambda: measure_static(out))
    _guard(out, "atomic-json", lambda: measure_atomic(out))
    cache = fresh_channel(token=False)  # directory only; samples live beside it
    # use the channel dir's parent temp as a cache by making a sibling folder
    sample_dir = cache + "-samples"
    os.makedirs(sample_dir, exist_ok=True)
    try:
        paths = _samples(sample_dir)
    except Exception as ex:
        out.fail("sample-videos", 0, str(ex))
        traceback.print_exc()
        return
    real_sound = None

    def _sound():
        nonlocal real_sound
        real_sound = measure_sound(out, paths)

    _guard(out, "sound", _sound)
    if real_sound is None:
        import post
        real_sound = post.sound_problem
    _guard(out, "post", lambda: measure_post(out, real_sound))
    _guard(out, "thumbnail-states", lambda: measure_thumbs(out))
    _guard(out, "learn-shares", lambda: measure_learn(out))
    _guard(out, "properties", lambda: measure_props(out))
    _guard(out, "login-channel-match", lambda: measure_login(out))
    _guard(out, "dashboard-gate", lambda: measure_gate(out))
    shutil.rmtree(cache, ignore_errors=True)
    shutil.rmtree(sample_dir, ignore_errors=True)
