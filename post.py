"""Upload finished Shorts to a channel and schedule them (YouTube Data API v3). Run through run.py:

    python run.py <key> login     # ONCE per channel, in a terminal: browser sign-in, pick the channel
    python run.py <key> whoami    # which channel the saved login posts to
    python run.py <key> plan      # what the next run would upload and when (uploads nothing)
    python run.py <key> post      # upload the next Shorts, each scheduled for its time slot
    python run.py <key> thumbs    # retry custom thumbnails that are still pending

Every Short is uploaded PRIVATE with a publishAt time, so YouTube makes it public at that slot by itself; the
computer does not need to be awake then. Posted files move to posted/<date>/ and every upload is recorded in
data/posted.json (video id, slot, title).

Rules this file keeps:
  - Every file is checked for sound right before upload. No audio stream, or audio that is silence, is never
    uploaded: the file moves to review/ and the log says why.
  - Nothing is ever deleted on YouTube. There is no delete call in this repo. Re-posting a fixed copy after
    deleting the old one can be seen as spam (docs/YOUTUBE-RULES.md).
  - The upload limit (uploadLimitExceeded) and the API quota (quotaExceeded) stop the run with a plain log line;
    the rest go on the next run.
  - A custom thumbnail refused with 403 is marked and not retried: the channel needs phone verification first.

Google app: one Google Cloud project for all channels (secrets/client_secret.json at the repo root, or in the
channel's own secrets/), one login per channel (channels/<key>/secrets/yt_token.pkl). See docs/SETUP.md.
"""
import datetime as dt
import fcntl
import os
import pickle
import shutil
import sys
import threading
import time

import common
from common import CFG, REPO, load_json, log, p, recover_json, save_json

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.force-ssl"]  # force-ssl: read status, set thumbnails, unschedule blocked uploads
SECRET = next((f for f in (p("secrets", "client_secret.json"), os.path.join(REPO, "secrets", "client_secret.json"))
               if os.path.exists(f)), os.path.join(REPO, "secrets", "client_secret.json"))
TOKEN = p("secrets", "yt_token.pkl")
CHANNEL = p("secrets", "yt_channel.json")
LEDGER = p("data", "posted.json")
PC = CFG.get("post", {})
NAME = CFG.get("channel_name") or os.path.basename(os.path.normpath(common.ROOT))


def _creds(interactive=False):
    from google.auth.transport.requests import Request
    creds = None
    if os.path.exists(TOKEN):
        with open(TOKEN, "rb") as f:
            creds = pickle.load(f)
    if creds and not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as ex:
            if not interactive:
                raise RuntimeError(f"YouTube login no longer works ({ex}). Run: python run.py <key> login")
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("no YouTube login yet. Run once in a terminal: python run.py <key> login")
        if not os.path.exists(SECRET):
            raise RuntimeError(f"missing {SECRET}: download the OAuth client (Desktop app) from Google Cloud, see docs/SETUP.md")
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(SECRET, SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent select_account")
    os.makedirs(p("secrets"), exist_ok=True)
    with open(TOKEN, "wb") as f:
        pickle.dump(creds, f)
    os.chmod(TOKEN, 0o600)
    return creds


def _yt(interactive=False):
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=_creds(interactive), cache_discovery=False)


def _my_channel(yt):
    r = yt.channels().list(part="snippet", mine=True).execute()
    items = r.get("items", [])
    if not items:
        return None
    it = items[0]
    return {"id": it["id"], "title": it["snippet"]["title"], "handle": it["snippet"].get("customUrl", "")}


def cmd_login():
    """Sign in until the right channel is picked (Google's chooser reopens after a wrong pick, up to 6 tries).
    With post.channel_id empty, the first channel picked is saved and its id printed: put it in config.json."""
    want = PC.get("channel_id")
    tried = []
    for attempt in range(6):
        for f in (TOKEN, CHANNEL):  # always a fresh sign-in, never reuse a login for another channel
            if os.path.exists(f):
                os.remove(f)
        if attempt:
            print(f"\nOpening Google again (try {attempt + 1} of 6). Tried so far: {', '.join(tried)}")
        yt = _yt(interactive=True)
        ch = _my_channel(yt)
        got = f"{ch['title']} {ch['handle']}" if ch else "a Google account with no YouTube channel"
        log(f"post login: picked {got} ({ch['id'] if ch else '-'})")
        if ch and (not want or ch["id"] == want):
            save_json(CHANNEL, ch)
            print(f"\nLogged in. Shorts will post to: {ch['title']} {ch['handle']} ({ch['id']})")
            if not want:
                print(f"Put this in channels/<key>/config.json as post.channel_id: {ch['id']}")
            break
        os.remove(TOKEN)
        tried.append(got)
        print(f"\nThat was {got}, NOT the {NAME} channel ({PC.get('channel_handle', want)}).")
        print("On Google's screen pick the Google account that owns it; if it then lists channels or")
        print("'brand accounts', pick the right one.")
    else:
        print("\nStopped after 6 tries. Nothing saved, nothing posted.")


def cmd_whoami():
    ch = _my_channel(_yt())
    saved = load_json(CHANNEL, {})
    print(f"login posts to: {ch}\nsaved at login: {saved}")


def _day_plan(d):
    """(per_day, times) for date d. post.schedule is an optional posting-frequency test: a list of
    {"from": "YYYY-MM-DD", "per_day": N, "times": [...]}; the last entry whose "from" is on or before d wins.
    Days before the first entry use post.per_day / post.times. post.ramp gives a new channel a slow start."""
    per, times = PC.get("per_day", 0), PC.get("times", [])
    ramp = PC.get("ramp")
    if ramp:  # [{days, per_day, times}, ...] counted from the channel's first upload
        first = min((e["slot"][:10] for e in load_json(LEDGER, [])), default=None)
        day = (d - (dt.date.fromisoformat(first) if first else dt.date.today())).days
        for e in ramp:
            per, times = e.get("per_day", per), e.get("times", times)
            if "days" in e and day < e["days"]:
                break
            day -= e.get("days", 0)
    for e in sorted(PC.get("schedule") or [], key=lambda e: e["from"]):
        if e["from"] <= d.isoformat():
            per, times = e.get("per_day", per), e.get("times", times)
    return per, sorted(times)[:per]


def _slots(now):
    """Publish slots from lead_minutes to horizon_hours ahead, as aware local datetimes. The ledger stops any
    slot being filled twice. A shorter horizon means what the daily study learns reaches viewers sooner."""
    lead = dt.timedelta(minutes=PC.get("lead_minutes", 60))
    hours = PC.get("horizon_hours", 120)
    end = now + dt.timedelta(hours=hours)
    out = []
    for day in range(int(hours // 24) + 2):
        d = (now + dt.timedelta(days=day)).date()
        for t in _day_plan(d)[1]:
            hh, mm = map(int, t.split(":"))
            when = dt.datetime.combine(d, dt.time(hh, mm)).astimezone()
            if now + lead <= when <= end:
                out.append(when)
    return sorted(out)


def _problems():
    """Everything that must be true before anything is uploaded. Empty list = good to go."""
    bad = []
    if not PC.get("per_day") or not PC.get("times"):
        bad.append("post.per_day / post.times not set")
    if not (PC.get("titles") or PC.get("title") or PC.get("titles_from_manifest")):
        bad.append("post.titles not set (write your own; nothing is made up)")
    if not os.path.exists(TOKEN):
        bad.append("no YouTube login yet (python run.py <key> login)")
    return bad


def _queue():
    names = sorted(f[:-4] for f in os.listdir(p("ready")) if f.endswith(".mp4") and ".part" not in f) if os.path.isdir(p("ready")) else []
    out = []
    for n in names:
        m = load_json(p("data", "manifests", n + ".json"), {})
        if PC.get("titles_from_manifest") and not m.get("title") and not (PC.get("titles") or PC.get("title")):
            continue  # this channel takes each video's title from its manifest; none and no fallback, no post
        out.append((n, m))
    return out


def _variant(slot):
    """Description/title test arm for a slot (config post.variants). Rotates by day AND slot, so every arm gets
    every posting time equally: day d, slot k -> arm (d + k) % arms. No variants -> arm A, the plain config."""
    vs = PC.get("variants") or []
    if not vs or slot is None:
        return {"id": "A"}
    times = _day_plan(slot.date())[1]
    k = times.index(slot.strftime("%H:%M")) if slot.strftime("%H:%M") in times else slot.hour
    return vs[(slot.date().toordinal() + k) % len(vs)]


def _title_desc(i, m, slot=None):
    v = _variant(slot)
    titles = v.get("titles") or PC.get("titles") or [PC.get("title", "")]
    title = titles[i % len(titles)][:100]
    desc = v["description"] if v.get("description") is not None else PC.get("description", "")
    if PC.get("titles_from_manifest") and m.get("title"):
        title, desc = m["title"][:100], m.get("description", desc)
    cred = m.get("credit") or {}
    if PC.get("credit_line", True) and cred.get("url"):
        desc = (desc + "\n\n" if desc else "") + f"Clip: {(cred.get('channel') or 'source').strip()} {cred['url']}"
    return title, desc[:5000], v["id"]


def _plan(now):
    ledger = load_json(LEDGER, [])
    taken = {e["slot"] for e in ledger if e.get("slot")}
    names = {e["name"] for e in ledger if e.get("name")}
    slots = [s for s in _slots(now) if s.isoformat(timespec="minutes") not in taken]
    queue = [(n, m) for (n, m) in _queue() if n not in names]
    start = len(ledger)
    return [(slot, n, m, *_title_desc(start + i, m, slot)) for i, (slot, (n, m)) in enumerate(zip(slots, queue))]


# One post run at a time. The mutex covers two threads in this process; the flock covers two processes.
_POST_MUTEX = threading.Lock()
_POST_LOCK_FH = None
_POST_LOCK_OWNER = None


def begin_post(owner="run"):
    """Take the post lock. False when another run holds it, so that run does not upload."""
    global _POST_LOCK_FH, _POST_LOCK_OWNER
    if not _POST_MUTEX.acquire(blocking=False):
        return False
    try:
        os.makedirs(p("data"), exist_ok=True)
        fh = open(p("data", "post.lock"), "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        _POST_LOCK_FH = fh
        _POST_LOCK_OWNER = owner
        recover_json(LEDGER)
        return True
    except Exception:
        _POST_MUTEX.release()
        raise


def end_post(owner="run"):
    """Release the post lock if this owner holds it."""
    global _POST_LOCK_FH, _POST_LOCK_OWNER
    if _POST_LOCK_OWNER != owner:
        return
    _POST_LOCK_OWNER = None
    fh = _POST_LOCK_FH
    _POST_LOCK_FH = None
    if fh is not None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()
    _POST_MUTEX.release()


def release_post_lock():
    """Drop the post lock after a crashed run, whoever holds it."""
    owner = _POST_LOCK_OWNER
    if owner is not None:
        end_post(owner)


def _park(entry):
    """Move a recorded Short's files from ready/ to posted/<date>/. Missing files are already parked."""
    day = p("posted", entry["slot"][:10])
    os.makedirs(day, exist_ok=True)
    name = entry["name"]
    for ext in (".mp4", ".jpg", ".txt", "_thumb.jpg"):
        src = p("ready", name + ext)
        if os.path.exists(src):
            shutil.move(src, os.path.join(day, name + ext))
    return os.path.join(day, name + "_thumb.jpg")


def cmd_plan():
    now = dt.datetime.now().astimezone()
    for b in _problems():
        print("BLOCKED:", b)
    q = _queue()
    print(f"{len(q)} Shorts ready to post, {common.ready_count()} in ready/ in total")
    for slot, n, m, title, desc, var in _plan(now):
        print(f"  {slot:%a %H:%M}  {n}  set {var}  title={title!r}")


def sound_problem(path):
    """Why this file must not be uploaded for sound reasons, or None. Checked right before every upload."""
    if not common.has_audio(path):
        return "no audio stream"
    mv = common.mean_volume_db(path)
    if mv is None:
        return "could not read the audio"
    if mv < PC.get("min_mean_volume_db", -50):
        return f"audio is silent (mean volume {mv:.0f} dB)"
    return None


def _to_review(n, why):
    os.makedirs(p("review"), exist_ok=True)
    for ext in (".mp4", ".jpg", "_thumb.jpg"):
        if os.path.exists(p("ready", n + ext)):
            shutil.move(p("ready", n + ext), p("review", n + ext))
    log(f"post: {n} NOT uploaded: {why}. Moved to review/; fix the file and put it back in ready/.")


def _reason(ex):
    """The machine reason of a YouTube API error (uploadLimitExceeded, quotaExceeded, ...) or ''."""
    try:
        import json
        j = json.loads(ex.content.decode("utf-8", "ignore"))
        errs = (j.get("error") or {}).get("errors") or []
        return errs[0].get("reason", "") if errs else ""
    except Exception:
        return ""


def _upload(yt, path, title, desc, publish_at):
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
    body = {"snippet": {"title": title, "description": desc, "tags": PC.get("tags", []),
                        "categoryId": str(PC.get("category_id", "22"))},  # 22 = People & Blogs
            "status": {"privacyStatus": "private",
                       "publishAt": publish_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(path, mimetype="video/mp4", resumable=True, chunksize=-1))
    resp, tries = None, 0
    while resp is None:
        try:
            _, resp = req.next_chunk()
        except HttpError as ex:
            if ex.resp.status in (500, 502, 503, 504) and tries < 5:
                tries += 1
                time.sleep(2 ** tries)
            else:
                raise
        except (ConnectionError, TimeoutError, OSError):
            if tries >= 5:
                raise
            tries += 1
            time.sleep(2 ** tries)
    return resp["id"]


def cmd_run():
    """Returns the number uploaded. Raises only on login problems, so the daily job can report them."""
    if not PC.get("enabled"):
        log("post: off (config post.enabled false)")
        return 0
    bad = _problems()
    if bad:
        log("post: not posting: " + "; ".join(bad))
        return 0
    yt = _yt()
    want = PC.get("channel_id") or load_json(CHANNEL, {}).get("id")
    ch = _my_channel(yt)
    if not ch or ch["id"] != want:
        log(f"post: login is for {ch}, not the {NAME} channel {PC.get('channel_handle', want)}. Not posting.")
        common.notify(f"{NAME} posting stopped: the saved login is for another channel")
        return 0
    if not begin_post("run"):
        log("post: another post is already running. This one uploads nothing; the next run continues.")
        return 0
    try:
        return _cmd_run_locked(yt, ch)
    finally:
        end_post("run")


def _cmd_run_locked(yt, ch):
    """Upload while the post lock is held. The ledger row is saved before the file moves, so a crash
    after YouTube accepts the upload does not send it again and does not give the slot to another Short."""
    from googleapiclient.errors import HttpError
    try:
        cmd_thumbs(0)
    except Exception as ex:
        log(f"post: thumbnail retry failed: {ex!r}"[:300])
    now = dt.datetime.now().astimezone()
    ledger = load_json(LEDGER, [])
    for e in ledger:
        if e.get("video_id"):
            _park(e)
    done = 0
    for slot, n, m, title, desc, var in _plan(now):
        path = p("ready", n + ".mp4")
        why = sound_problem(path) if os.path.exists(path) else "file is no longer in ready/"
        if why:
            if os.path.exists(path):
                _to_review(n, why)
            continue
        try:
            vid = _upload(yt, path, title, desc, slot)
        except HttpError as ex:
            r = _reason(ex)
            if r == "uploadLimitExceeded":
                log(f"post: YouTube's upload limit for this channel was reached after {done} upload(s) "
                    f"(uploadLimitExceeded). The rest go on the next run. Phone-verifying the channel raises the limit.")
            elif r in ("quotaExceeded", "dailyLimitExceeded"):
                log(f"post: the Google Cloud project's daily API quota is used up ({r}). The rest go on the next run.")
            else:
                log(f"post: upload of {n} failed, stopping for today: {ex!r}"[:400])
            break
        except Exception as ex:
            log(f"post: upload of {n} failed (network?), stopping for today: {ex!r}"[:400])
            break
        slot_iso = slot.isoformat(timespec="minutes")
        ledger = load_json(LEDGER, [])
        if any(e.get("name") == n or e.get("slot") == slot_iso for e in ledger):
            for e in ledger:
                if e.get("video_id"):
                    _park(e)
            continue
        entry = {"name": n, "video_id": vid, "slot": slot_iso, "title": title, "variant": var,
                 "thumb_path": p("posted", slot_iso[:10], n + "_thumb.jpg"),
                 "channel": ch["id"], "uploaded": dt.datetime.now().isoformat(timespec="seconds")}
        ledger.append(entry)
        save_json(LEDGER, ledger)   # record the id before moving the file
        entry["thumb_path"] = _park(entry)
        save_json(LEDGER, ledger)
        log(f"post: {n} uploaded as https://youtu.be/{vid}, goes public {slot:%a %b %d %H:%M}")
        done += 1
    if done:
        try:
            cmd_thumbs(PC.get("thumb_wait_minutes", 20))
        except Exception as ex:
            log(f"post: thumbnails failed: {ex!r}"[:300])
    try:
        _prune_posted()
    except Exception as ex:
        log(f"post: prune failed: {ex!r}"[:300])
    return done


def _prune_posted():
    """Delete the LOCAL video file of every Short that went public more than post.keep_posted_video_hours ago
    (default 48). It is on YouTube by then. Cover pictures stay. Set the key to 0 to keep every file.
    This never touches anything on YouTube."""
    keep = PC.get("keep_posted_video_hours", 48)
    if not keep:
        return 0
    cut = dt.datetime.now().astimezone() - dt.timedelta(hours=keep)
    n = freed = 0
    for e in load_json(LEDGER, []):
        if not e.get("video_id") or dt.datetime.fromisoformat(e["slot"]) > cut:
            continue
        f = p("posted", e["slot"][:10], e["name"] + ".mp4")
        if os.path.exists(f):
            freed += os.path.getsize(f)
            os.remove(f)
            n += 1
    if n:
        log(f"post: deleted {n} local posted video file(s) live for {keep}+ h, {freed / 1e9:.1f} GB freed")
    return n


def cmd_thumbs(wait_minutes=0):
    """Put each uploaded Short's cover frame (<name>_thumb.jpg) on YouTube. YouTube only accepts a thumbnail once
    processing has succeeded, so this checks status and retries pending ones, waiting up to wait_minutes; anything
    still pending is retried on the next run. A 403 means the channel isn't allowed custom thumbnails yet (phone
    verification); those are marked and not retried. Thumbnails are mostly seen outside the Shorts feed."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
    if not PC.get("thumbnails", True):
        return 0
    ledger = load_json(LEDGER, [])
    pending = [e for e in ledger if not e.get("thumb")]
    if not pending:
        return 0
    yt = _yt()
    deadline, done = time.time() + wait_minutes * 60, 0
    while pending:
        status = {}
        for i in range(0, len(pending), 50):
            ids = ",".join(e["video_id"] for e in pending[i:i + 50])
            for it in yt.videos().list(part="processingDetails", id=ids).execute().get("items", []):
                status[it["id"]] = it.get("processingDetails", {}).get("processingStatus")
        for e in list(pending):
            st = status.get(e["video_id"])
            path = e.get("thumb_path") or p("posted", e["slot"][:10], e["name"] + "_thumb.jpg")
            if st == "succeeded":
                if not os.path.exists(path):
                    e["thumb"] = "no thumbnail file"
                else:
                    try:
                        yt.thumbnails().set(videoId=e["video_id"],
                                            media_body=MediaFileUpload(path, mimetype="image/jpeg")).execute()
                        e["thumb"] = "set " + dt.datetime.now().isoformat(timespec="seconds")
                        done += 1
                        log(f"post: thumbnail set on {e['name']} (https://youtu.be/{e['video_id']})")
                    except HttpError as ex:
                        e["thumb_error"] = str(ex)[:300]
                        if ex.resp.status == 403:
                            e["thumb"] = "refused 403"
                            log(f"post: YouTube refused the thumbnail for {e['name']} (403: this channel isn't allowed "
                                f"custom thumbnails yet; phone-verify it in YouTube, then clear the 'thumb' mark to retry)")
                        else:
                            log(f"post: thumbnail for {e['name']} failed, will retry: {ex!r}"[:300])
                            continue
                pending.remove(e)
            elif st in ("failed", "rejected", "terminated"):
                e["thumb"] = f"skipped: processing {st}"
                pending.remove(e)
        save_json(LEDGER, ledger)
        if not pending or time.time() > deadline:
            break
        time.sleep(45)
    if pending:
        log(f"post: {len(pending)} thumbnail(s) waiting for YouTube processing, retried next run")
    return done


def main(argv):
    cmd = argv[0] if argv else "plan"
    fn = {"login": cmd_login, "whoami": cmd_whoami, "plan": cmd_plan, "post": cmd_run, "run": cmd_run,
          "thumbs": lambda: cmd_thumbs(10)}.get(cmd)
    if not fn:
        print("post commands: login whoami plan post thumbs")
        return 1
    fn()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
