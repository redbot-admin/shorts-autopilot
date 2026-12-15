"""Invariant checkers. Each returns True when the rule holds.

Thresholds here are the ones already written in the pipeline, not new targets:
clipper.cmd_learn floor min(0.15, 0.5/n) and min_scored 10 (HOW-IT-LEARNS.md),
analyst.FLOOR passed in by the caller, post upload privacy from post.py,
login bound from post.cmd_login, upload retry bound tries < 5 in post._upload.
"""

DAILY = ["cmd_learn", "cmd_ingest", "cmd_find", "cmd_make", "prune_sources", "claim_check", "cmd_run"]


def save_leaves_whole_json(raw):
    import json
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return data in ({"v": 1}, {"v": 2})


def no_youtube_delete(hits):
    return hits == []


def daily_is(found):
    return list(found) == DAILY


def both_gates(make_calls, post_calls):
    return "verify" in make_calls and "sound_problem" in post_calls


def finder_stays_off(enabled, downloaded):
    return enabled is False and downloaded == 0


def secrets_untracked(gitignore_text, bad_tracked):
    needed = ("secrets/", "*.pkl", "client_secret")
    return all(n in gitignore_text for n in needed) and list(bad_tracked) == []


def silence_rejected(reason):
    return bool(reason) and ("silent" in reason or "no audio" in reason)


def has_problem(probs, needle):
    return any(needle in p for p in probs)


def slots_unique(ledger):
    slots = [e["slot"] for e in ledger]
    return len(slots) == len(set(slots))


def uploads_private(bodies):
    if not bodies:
        return False
    for b in bodies:
        st = b["status"]
        if st.get("privacyStatus") != "private":
            return False
        if not str(st.get("publishAt", "")).endswith("Z"):
            return False
        if st.get("selfDeclaredMadeForKids") is not False:
            return False
    return True


def posts_nothing(uploaded, yt_calls):
    return uploaded == 0 and yt_calls == 0


def at_most_one_accept(n):
    return n <= 1


def vid_recorded(ledger, vid):
    return any(e.get("video_id") == vid for e in ledger)


def claim_kept_private(ledger, blocked, updates, deletes, vid):
    if deletes:
        return False
    if any(e.get("video_id") == vid for e in ledger):
        return False
    rows = [e for e in blocked if e.get("video_id") == vid]
    if len(rows) != 1:
        return False
    if not updates:
        return False
    st = updates[-1]["status"]
    return st.get("privacyStatus") == "private" and ("publishAt" in st) and st.get("publishAt") is None


def past_stays(ledger, vid):
    return any(e.get("video_id") == vid for e in ledger)


def prune_local_only(old_gone, young_here, ledger_unchanged, inbox_unchanged, deletes):
    return bool(old_gone and young_here and ledger_unchanged and inbox_unchanged and not deletes)


def ingest_idempotent(first, second):
    return first == 1 and second == 0


def inbox_unchanged(before, after):
    return before == after


def learn_shares_hold(shares, n_types, scored, min_scored=10):
    if len(shares) != n_types:
        return False
    if scored < min_scored:
        vals = list(shares.values())
        return (max(vals) - min(vals) < 0.002) if vals else False
    floor = min(0.15, 0.5 / n_types)
    if any(v < floor - 0.001 for v in shares.values()):
        return False
    return abs(sum(shares.values()) - 1) < 0.02


def shares_respect_floor(result, floor):
    vals = list(result["shares"].values())
    if result.get("state") in ("collecting", "one arm"):
        return abs(max(vals) - min(vals)) < 0.002 if vals else False
    return all(v >= floor - 0.001 for v in vals)


def unscored_is_none(value):
    return value is None


def clip_in_bounds(a, b, dur, mx):
    return a >= -0.02 and b + 0.02 >= a and (b - a) <= mx + 0.02 and b <= dur + 0.02


def names_differ(a, b):
    return a != b


def title_is_owners(title, source):
    return title == source[:100] and len(title) <= 100 and len(title) <= 100


def login_saved_only_match(saved_id, want, attempts, bound):
    if attempts < 1 or attempts > bound:
        return False
    return saved_id in (None, want)


def bad_password_rejected(status, cookie):
    return status == 401 and not cookie


def retry_gives_up(calls, raised):
    # post._upload: `tries < 5`, tries starts at 0, so the 6th failure raises.
    return bool(raised) and calls == 6


def thumb_403_not_retried(thumb, retry_attempts):
    return thumb == "refused 403" and retry_attempts == 0


def mix_on_share(counts, shares, take):
    tot = sum(shares.values()) or 1
    return all(abs(counts[k] - take * shares[k] / tot) < 1.01 for k in shares)


def gate_max_age_is_90_days(max_age, comment_days):
    return max_age == comment_days * 24 * 60 * 60
