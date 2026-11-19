"""Dashboard data for every channel: public counts, every posted Short with its views and views at 48 h, YouTube
Analytics daily views and subscribers (when the channel has an analytics login), and each channel's learn.json.
Writes web/site/data.json + web/site/learn.json (+ web/site/analyst.json when analyst.py exists), then deploys
web/site to Cloudflare Pages behind a password (web/functions/_middleware.js).

    python stats.py login <key>   # ONCE per channel, in a terminal: read-only YouTube Analytics login
    python stats.py build         # numbers from YouTube -> web/site/*.json (no deploy)
    python stats.py deploy        # web/site -> Cloudflare Pages
    python stats.py daily         # build, then deploy if channels.json dashboard.deploy is true (scheduled job)

Two logins per channel, kept apart so stats can never break posting:
  channels/<key>/secrets/yt_token.pkl            posting login (made by `run.py <key> login`); read here.
  channels/<key>/secrets/yt_analytics_token.pkl  read-only analytics login (made by `stats.py login <key>`).
                                                 Optional: without it the dashboard still shows public counts
                                                 and per-Short views from the Data API.
YouTube Analytics runs 1 to 2 days behind, so the newest days and the newest Shorts are missing there at first.
"""
import datetime as dt
import glob
import os
import pickle
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
os.environ.pop("CHANNEL_HOME", None)   # stats works across all channels from the repo root
sys.path.insert(0, REPO)
from common import load_json, log, save_json, views_at  # noqa: E402

WEB = os.path.join(REPO, "web")
SITE = os.path.join(WEB, "site")
REGISTRY = os.path.join(REPO, "channels.json")
A_SCOPES = ["https://www.googleapis.com/auth/yt-analytics.readonly",
            "https://www.googleapis.com/auth/youtube.readonly"]
COLORS = ["#2f6fdf", "#d0632b", "#2e9d6b", "#8a5ad6", "#c2417a", "#8a7a1f", "#2a8ea6", "#6b6b6b"]


def now_local():
    return dt.datetime.now().astimezone()


def registry():
    """channels.json, or (when it doesn't exist yet) every channels/<key>/ with a config.json except the example."""
    reg = load_json(REGISTRY, None)
    if reg:
        return reg
    chans = []
    for cfg in sorted(glob.glob(os.path.join(REPO, "channels", "*", "config.json"))):
        key = os.path.basename(os.path.dirname(cfg))
        if key == "example":
            continue
        c = load_json(cfg, {})
        chans.append({"key": key, "name": c.get("channel_name") or key})
    return {"channels": chans, "dashboard": {}}


def homes():
    """(channel dict, its folder) for every registered channel whose folder exists."""
    out = []
    for i, c in enumerate(registry().get("channels", [])):
        home = os.path.join(REPO, "channels", c["key"])
        if os.path.isdir(home):
            c = dict(c, color=c.get("color") or COLORS[i % len(COLORS)])
            out.append((c, home))
    return out


def _load_creds(path):
    from google.auth.transport.requests import Request
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        creds = pickle.load(f)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())   # refreshed in memory only; the file stays as the login wrote it
    return creds


def yt_for(home):
    """Data API client with the channel's posting login, or None."""
    from googleapiclient.discovery import build
    creds = _load_creds(os.path.join(home, "secrets", "yt_token.pkl"))
    return build("youtube", "v3", credentials=creds, cache_discovery=False) if creds else None


def yta_for(home):
    """YouTube Analytics client with the channel's read-only analytics login, or None."""
    from googleapiclient.discovery import build
    creds = _load_creds(os.path.join(home, "secrets", "yt_analytics_token.pkl"))
    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False) if creds else None


def cmd_login(argv):
    """Read-only analytics login for one channel, checked against its config post.channel_id."""
    if not argv:
        print("usage: python stats.py login <channel-key>")
        return 1
    key = argv[0]
    home = os.path.join(REPO, "channels", key)
    cfg = load_json(os.path.join(home, "config.json"), None)
    if cfg is None:
        print(f"no channels/{key}/config.json")
        return 1
    want = (cfg.get("post") or {}).get("channel_id")
    secret = next((f for f in (os.path.join(home, "secrets", "client_secret.json"),
                               os.path.join(REPO, "secrets", "client_secret.json")) if os.path.exists(f)), None)
    if not secret:
        print("missing secrets/client_secret.json (docs/SETUP.md, step 4)")
        return 1
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    tok = os.path.join(home, "secrets", "yt_analytics_token.pkl")
    os.makedirs(os.path.dirname(tok), exist_ok=True)
    for attempt in range(1, 7):
        creds = InstalledAppFlow.from_client_secrets_file(secret, A_SCOPES).run_local_server(port=0, prompt="consent select_account")
        it = (build("youtube", "v3", credentials=creds, cache_discovery=False).channels()
              .list(part="snippet", mine=True).execute().get("items") or [{}])[0]
        if it.get("id") and (not want or it["id"] == want):
            with open(tok, "wb") as f:
                pickle.dump(creds, f)
            os.chmod(tok, 0o600)
            print(f"Logged in. Stats will read {it['snippet']['title']} (read-only).")
            return 0
        print(f"That was {it.get('snippet', {}).get('title')!r}, not this channel ({want}). Try again ({attempt}/6).")
    print("Gave up after 6 tries.")
    return 1


def _snapshot(home, yt, pub, now):
    """Append current views/likes/comments of public Shorts to data/stats_history.json (same file the daily study
    uses) and return {video_id: (views, likes, comments)}."""
    hist_path = os.path.join(home, "data", "stats_history.json")
    hist = load_json(hist_path, {})
    out = {}
    ids = [e["video_id"] for e in pub]
    for i in range(0, len(ids), 50):
        r = yt.videos().list(part="statistics", id=",".join(ids[i:i + 50]), maxResults=50).execute()
        for it in r.get("items", []):
            v = it["statistics"]
            row = (int(v.get("viewCount", 0)), int(v.get("likeCount", 0) or 0), int(v.get("commentCount", 0) or 0))
            out[it["id"]] = row
            hist.setdefault(it["id"], []).append({"t": now.isoformat(timespec="minutes"), "views": row[0],
                                                  "likes": row[1], "comments": row[2]})
    save_json(hist_path, hist)
    return out, hist


def channel_data(c, home, now):
    """Everything the dashboard shows for one channel. Errors are recorded, never fatal."""
    m = {"key": c["key"], "name": c.get("name") or c["key"], "color": c["color"], "errors": []}
    led = [e for e in load_json(os.path.join(home, "data", "posted.json"), []) if e.get("video_id")]
    pub = [e for e in led if dt.datetime.fromisoformat(e["slot"]) <= now]
    m["posted"] = {"public": len(pub), "scheduled": len(led) - len(pub)}
    stats, hist = {}, {}
    try:
        yt = yt_for(home)
        if yt:
            it = (yt.channels().list(part="statistics", mine=True).execute().get("items") or [{}])[0]
            s = it.get("statistics") or {}
            m["public"] = {"subs": None if s.get("hiddenSubscriberCount") else int(s.get("subscriberCount", 0)),
                           "views": int(s.get("viewCount", 0)), "videos": int(s.get("videoCount", 0))}
            if pub:
                stats, hist = _snapshot(home, yt, pub, now)
        else:
            m["errors"].append("no posting login yet (python run.py <key> login)")
    except Exception as ex:
        m["errors"].append(f"Data API: {str(ex)[:160]}")
        log(f"stats: {c['key']} Data API skipped: {str(ex)[:120]}")
    try:
        yta = yta_for(home)
        if yta:
            today = now.date()
            r = yta.reports().query(ids="channel==MINE", startDate=(today - dt.timedelta(days=89)).isoformat(),
                                    endDate=today.isoformat(),
                                    metrics="views,subscribersGained,subscribersLost,estimatedMinutesWatched",
                                    dimensions="day", sort="day").execute()
            rows = r.get("rows") or []
            m["daily"] = [[x[0], int(x[1]), int(x[2]) - int(x[3]), int(x[4])] for x in rows]
            m["views90"] = sum(x[1] for x in m["daily"])
            m["net_subs90"] = sum(x[2] for x in m["daily"])
            m["analytics_through"] = rows[-1][0] if rows else None
    except Exception as ex:
        m["errors"].append(f"Analytics: {str(ex)[:160]}")
        log(f"stats: {c['key']} analytics skipped: {str(ex)[:120]}")
    shorts = []
    for e in pub:
        man = load_json(os.path.join(home, "data", "manifests", e["name"] + ".json"), {})
        slot = dt.datetime.fromisoformat(e["slot"])
        views, likes, comments = stats.get(e["video_id"], (None, None, None))
        snaps = hist.get(e["video_id"]) or []
        age_h = (now - slot).total_seconds() / 3600
        v48 = views_at(snaps, slot, 48) if snaps and age_h >= 48 else None
        shorts.append({"id": e["video_id"], "name": e["name"], "title": e.get("title") or man.get("title"),
                       "t": e["slot"], "style": man.get("style"), "seconds": man.get("seconds"),
                       "hook": bool(man.get("hook")), "layout": man.get("layout"),
                       "views": views, "likes": likes, "comments": comments,
                       "v48": round(v48) if v48 is not None else None, "age_h": round(age_h, 1)})
    shorts.sort(key=lambda x: x["t"], reverse=True)
    m["shorts"] = shorts
    return m


def build():
    os.makedirs(SITE, exist_ok=True)
    now = now_local()
    chans, learn = [], {}
    for c, home in homes():
        chans.append(channel_data(c, home, now))
        L = load_json(os.path.join(home, "data", "learn.json"), None)
        if L:
            lt = (load_json(os.path.join(home, "config.json"), {}).get("make") or {}).get("length_test") or {}
            if lt.get("enabled") and lt.get("arms"):
                L["length_arms"] = lt["arms"]
            learn[c["key"]] = L
    save_json(os.path.join(SITE, "data.json"), {"built": now.isoformat(timespec="minutes"), "channels": chans})
    save_json(os.path.join(SITE, "learn.json"), learn)

    # ---- ANALYST HOOK POINT ------------------------------------------------------------------------------------
    # analyst.py (the daily "why did it work" study across channels) plugs in here. It is optional: when the file
    # is missing the dashboard simply shows an empty Analyst section. analyst.run_all() is expected to write
    # web/site/analyst.json in the shape documented in web/site/app.js (renderAnalyst).
    try:
        import analyst  # noqa: F401
        analyst.run_all()
    except ImportError:
        pass
    except Exception as ex:
        log(f"stats: analyst failed: {str(ex)[:200]}")
    # ------------------------------------------------------------------------------------------------------------

    log(f"stats: built {len(chans)} channel(s), {sum(len(c['shorts']) for c in chans)} public Shorts, learn for {len(learn)}")


def deploy():
    dash = registry().get("dashboard") or {}
    project = dash.get("pages_project") or os.environ.get("PAGES_PROJECT")
    if not project:
        raise RuntimeError("set dashboard.pages_project in channels.json (docs/SETUP.md, dashboard step)")
    npx = shutil.which("npx")
    if not npx:
        raise RuntimeError("npx not found: install Node.js to deploy with wrangler")
    r = subprocess.run([npx, "--yes", "wrangler", "pages", "deploy", "site", "--project-name", project,
                        "--branch", "main", "--commit-dirty=true"], cwd=WEB, capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError("deploy failed: " + (r.stderr or r.stdout)[-400:])
    log("stats deploy: ok")


def cmd_daily(_a=None):
    build()
    if (registry().get("dashboard") or {}).get("deploy"):
        deploy()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    fn = {"login": cmd_login, "build": lambda a: build(), "deploy": lambda a: deploy(), "daily": cmd_daily}.get(cmd)
    if not fn:
        print(__doc__)
        sys.exit(1)
    sys.exit(fn(sys.argv[2:]) or 0)
