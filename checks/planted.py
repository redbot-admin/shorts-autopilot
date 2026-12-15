"""Each checker must FAIL on a copy that has a known defect.

A check that stays green on these copies is not trusted. The product tree is not modified.
"""
import json
import os
import shutil
import subprocess
import tempfile

from checks import checkers
from checks.harness import bind, fresh_channel, repo_path
from checks.measure import _delete_hits


def _expect_fail(out, name, held):
    if held:
        out.fail(f"planted-{name}", 0, "checker stayed green on a known defect")
    else:
        out.ok(f"planted-{name}", 1, "checker returned FAIL")


def run(out):
    raw_torn = "{"
    _expect_fail(out, "atomic-json", checkers.save_leaves_whole_json(raw_torn))

    tmp = tempfile.mkdtemp(prefix="planted-delete-")
    try:
        with open(os.path.join(tmp, "upload.py"), "w") as f:
            # Split so this source file does not itself contain a YouTube delete call.
            f.write("def bad(yt, video_id):\n    yt" + ".videos()" + ".delete(id=video_id).execute()\n")
        _n, hits = _delete_hits(tmp)
        _expect_fail(out, "no-youtube-delete", checkers.no_youtube_delete(hits))
    finally:
        shutil.rmtree(tmp)

    _expect_fail(out, "daily-order", checkers.daily_is(["cmd_learn", "cmd_ingest", "cmd_post"]))
    _expect_fail(out, "both-sound-gates", checkers.both_gates(["verify"], ["cmd_run"]))
    _expect_fail(out, "finder-default-off", checkers.finder_stays_off(True, 0))
    _expect_fail(out, "secrets-untracked", checkers.secrets_untracked("secrets/\n*.pkl\n", ["secrets/yt_token.pkl"]))
    _expect_fail(out, "silence-rejected", checkers.silence_rejected(None))
    _expect_fail(out, "verify-problem", checkers.has_problem([], "silent"))
    _expect_fail(out, "unique-slots", checkers.slots_unique([
        {"slot": "2026-12-16T12:00+00:00", "name": "A"},
        {"slot": "2026-12-16T12:00+00:00", "name": "B"},
    ]))
    _expect_fail(out, "private-upload", checkers.uploads_private([
        {"status": {"privacyStatus": "public", "publishAt": "2026-12-16T17:00:00Z", "selfDeclaredMadeForKids": False}},
    ]))
    _expect_fail(out, "post-disabled", checkers.posts_nothing(1, 1))
    _expect_fail(out, "double-accept", checkers.at_most_one_accept(2))
    _expect_fail(out, "ledger-remembers-upload", checkers.vid_recorded([{"video_id": "other"}], "vid1"))
    _expect_fail(out, "claim-no-delete", checkers.claim_kept_private(
        [], [{"video_id": "v"}], [{"status": {"privacyStatus": "private", "publishAt": None}}], ["deleted"], "v"))
    _expect_fail(out, "claim-one-record", checkers.claim_kept_private(
        [], [{"video_id": "v"}, {"video_id": "v"}],
        [{"status": {"privacyStatus": "private", "publishAt": None}}], [], "v"))
    _expect_fail(out, "past-upload-stays", checkers.past_stays([{"video_id": "other"}], "vidold"))
    _expect_fail(out, "prune-local-only", checkers.prune_local_only(False, True, True, True, []))
    _expect_fail(out, "ingest-idempotent", checkers.ingest_idempotent(1, 1))
    _expect_fail(out, "inbox-unchanged", checkers.inbox_unchanged({"a": (1, b"x")}, {}))
    _expect_fail(out, "learn-floor", checkers.learn_shares_hold({"stands": 0.99, "creator": 0.01}, 2, 12))
    _expect_fail(out, "names-differ", checkers.names_differ("SH_2026-12-15_01", "SH_2026-12-15_01"))
    _expect_fail(out, "owner-title", checkers.title_is_owners("A title the pipeline wrote", "Sunset over the bay"))
    _expect_fail(out, "login-mismatch", checkers.login_saved_only_match("WRONG", "CHRIGHT", 1, 6))
    _expect_fail(out, "retry-bound", checkers.retry_gives_up(99, False))
    _expect_fail(out, "thumb-403", checkers.thumb_403_not_retried("refused 403", 1))
    _expect_fail(out, "cookie-lifetime", checkers.gate_max_age_is_90_days(10 * 86400, 90))
    _expect_fail(out, "mix-share", checkers.mix_on_share({"a": 20, "b": 0}, {"a": 0.5, "b": 0.5}, 20))
    _expect_fail(out, "unscored-views", checkers.unscored_is_none(0))

    import analyst
    broken = analyst.judge({"blur": [10] * 16, "fill": [400] * 16}, seed=0, B=200)
    broken["state"] = "winner"
    broken["shares"] = {a: 0.0 for a in broken["shares"]}
    _expect_fail(out, "judge-floor", checkers.shares_respect_floor(broken, analyst.FLOOR))

    home = fresh_channel()
    try:
        import clipper
        _common, _post, clipper = bind(home)
        # Defective cut: longer than make.max_s. The real picker is checked against this same bound.
        mx = clipper.MC.get("max_s", 58)
        _expect_fail(out, "clip-bounds", checkers.clip_in_bounds(0.0, mx + 30, 200.0, mx))
    finally:
        shutil.rmtree(home, ignore_errors=True)

    _expect_fail(out, "dashboard-bad-password", _planted_gate_rejects_bad())


def _planted_gate_rejects_bad():
    """A middleware copy that treats every password as correct must not pass the checker."""
    src = open(repo_path("web", "functions", "_middleware.js"), encoding="utf-8").read()
    src = src.replace("if (given === want)", "if (true)", 1)
    tmp = tempfile.mkdtemp(prefix="planted-gate-")
    try:
        with open(os.path.join(tmp, "_middleware.js"), "w") as f:
            f.write(src)
        runner = """
import { onRequest } from "./_middleware.js";
const req = new Request("https://dash.example/login", {method: "POST",
  headers: {"content-type": "application/x-www-form-urlencoded"}, body: "password=wrong"});
const res = await onRequest({request: req, env: {DASH_PASSWORD: "secret", DASH_SECRET: "pepper"},
  next: async () => new Response("page", {status: 200})});
console.log(JSON.stringify({status: res.status, cookie: res.headers.get("set-cookie")}));
"""
        with open(os.path.join(tmp, "run.mjs"), "w") as f:
            f.write(runner)
        r = subprocess.run(["node", "run.mjs"], cwd=tmp, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return True  # checker did not get a result; treat as "did not fail the check"
        row = json.loads(r.stdout)
        return checkers.bad_password_rejected(row["status"], row["cookie"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
