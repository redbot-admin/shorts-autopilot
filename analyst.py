"""Analyst: the study that runs after every dashboard build. For every channel it reads the numbers, works out why
a Short did or didn't work, judges the A/B tests and changes what gets made next. Like a small analytics team.

    python analyst.py              # every channel: read YouTube, judge the tests, write the reports
    python analyst.py <key>        # one channel
    python analyst.py --offline    # no YouTube calls: re-judge from what is already saved

stats.py build runs it (schedule the stats job every 3 hours so each Short gets a views reading every 3 h and its
views 48 h after going public are interpolated between two real readings, not guessed).

Reads, per channel (channels.json):
  data/posted.json             every upload: video id, slot (when it goes public), title
  data/manifests/<name>.json   how each Short was made: kind, length arm, layout, hook, captions, source, and
                               "tests" (the A/B arms clipper.pick_arm gave it)
  YouTube Data API             views, likes, comments of each public Short up to 10 days old (1 quota unit per 50)
  YouTube Analytics API        per Short: views, engaged views, average % viewed, subscribers gained, shares
                               (1 to 2 days behind; needs `python stats.py login <key>`; the API has no swipe-away
                               rate or impressions for Shorts)
  data/trends/niche_scan.json  OPTIONAL market scan (shape: {niche_key: {label, n, days, median_views, small_share,
                               at, top: [{title, channel, views, subs, secs}]}}); config analyst.market lists keys
Writes:
  <channel>/data/analyst/snapshots.json  views over time per Short
  <channel>/data/levers.json             each test's arm shares for the next Shorts (clipper.pick_arm reads it)
  <channel>/data/analyst.json            the report: headline, numbers, why, tests, what changed, market, needs you
  web/site/analyst.json                  every channel's report, for the dashboard

How a test is judged (config make.tests; each Short gets one random arm per test, drawn separately per test):
  score = views 48 h after going public, compared on a log scale (one Short can get 100x another)
  fewer than N_LEAN Shorts in any arm: equal shares ("collecting")
  then share = FLOOR + rest x P(arm is best), P = how often the arm has the highest median in 2,000 resamples
  P >= 0.95 with N_WIN+ Shorts in every arm: "winner"; the others keep FLOOR so a change at YouTube still shows up
Why (each Short 48 h old), a rule of thumb, labelled as a guess on the dashboard:
  few views but watched well      -> YouTube showed it to few people (topic, source, originality, the channel)
  few views and watched badly     -> people left early: the first seconds are the problem
Confidence words in the report: "measured" (a YouTube number), "pattern" (a comparison that wasn't randomised, or
a small sample), "guess" (a read). Nothing in a report is typed by hand except config analyst.proposals.
"""
import datetime as dt
import math
import os
import random
import sys
from collections import Counter
from statistics import median

CODE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CODE)
from common import load_json, log, save_json  # noqa: E402

FLOOR, N_LEAN, N_WIN, P_LEAN, P_WIN = 0.15, 6, 15, 0.80, 0.95
KEEP_DAYS = 10          # stop reading a Short's views after this many days
MIN_SCORED = 5          # below this many 48 h scores the channel read is "too early"
OFFLINE = False


# ---------------------------------------------------------------- small helpers
def _ts(s):
    return dt.datetime.fromisoformat(s)


def _now():
    return dt.datetime.now().astimezone()


def _fmt(n):
    return "-" if n is None else f"{round(n):,}"


def _pct(x):
    return "-" if x is None else f"{x:.0f}%"


def _med(xs):
    xs = [x for x in xs if x is not None]
    return median(xs) if xs else None


def _cfg(home):
    return load_json(os.path.join(home, "config.json"), {})


def _hp(home, *parts):
    return os.path.join(home, "data", *parts)


# ---------------------------------------------------------------- reading YouTube
def snapshot(home, yt, led, now):
    """Append a views reading for every public Short under KEEP_DAYS old (at most one per 2 h)."""
    path = _hp(home, "analyst", "snapshots.json")
    S = load_json(path, {})
    live = [e for e in led if e.get("video_id") and _ts(e["slot"]) <= now
            and (now - _ts(e["slot"])).total_seconds() <= KEEP_DAYS * 86400]
    for i in range(0, len(live), 50):
        res = yt.videos().list(part="statistics", id=",".join(e["video_id"] for e in live[i:i + 50]),
                               maxResults=50).execute()
        for v in res.get("items", []):
            st = v.get("statistics", {})
            rows = S.setdefault(v["id"], [])
            if rows and (now - _ts(rows[-1][0])).total_seconds() < 7200:
                continue
            rows.append([now.isoformat(timespec="minutes"), int(st.get("viewCount", 0)),
                         int(st.get("likeCount", 0) or 0), int(st.get("commentCount", 0) or 0)])
    save_json(path, S)
    return S


def retention(yta, ids, since):
    """{video_id: {views, engaged, avp, avd, likes, shares, subs}} from YouTube Analytics (1 to 2 days behind)."""
    out = {}
    if not yta or not ids:
        return out
    end = _now().date().isoformat()
    for i in range(0, len(ids), 200):
        r = yta.reports().query(ids="channel==MINE", startDate=since, endDate=end, dimensions="video",
                                metrics="views,engagedViews,averageViewPercentage,averageViewDuration,likes,shares,subscribersGained",
                                filters="video==" + ",".join(ids[i:i + 200]), maxResults=200).execute()
        for row in r.get("rows") or []:
            out[row[0]] = {"views": int(row[1]), "engaged": int(row[2]), "avp": round(float(row[3]), 1),
                           "avd": round(float(row[4]), 1), "likes": int(row[5]), "shares": int(row[6]), "subs": int(row[7])}
    return out


def views_at(readings, slot, hours):
    """Views `hours` after `slot`, interpolated between the readings either side; None without both sides.
    readings: [[iso, views, ...], ...] in any order."""
    target = slot + dt.timedelta(hours=hours)
    rs = sorted(((_ts(r[0]), r[1]) for r in readings), key=lambda x: x[0])
    before = [r for r in rs if r[0] <= target]
    after = [r for r in rs if r[0] >= target]
    if before and after:
        (ta, va), (tb, vb) = before[-1], after[0]
        if tb == ta:
            return float(va)
        if (tb - ta).total_seconds() > 30 * 3600:     # readings too far apart to trust a straight line
            return None
        return va + (vb - va) * (target - ta).total_seconds() / (tb - ta).total_seconds()
    return None


# ---------------------------------------------------------------- the Shorts table
def _layout(s):
    if not isinstance(s, str) or not s:
        return None
    s = s.lower()
    return "vertical" if s.startswith("vertical") else "zoom" if "4:5" in s else "fill" if "9:16" in s else "blur"


def shorts_table(home, led, snaps, extra_v48, ret, now, tz):
    """One row per public Short: features (from manifest and ledger), views at 24 h / 48 h, retention."""
    hist = load_json(_hp(home, "stats_history.json"), {})      # clipper.cmd_learn readings (extra coverage)
    rows = []
    for e in led:
        if not e.get("video_id") or e.get("blocked") or _ts(e["slot"]) > now:
            continue
        slot = _ts(e["slot"])
        m = load_json(_hp(home, "manifests", e["name"] + ".json"), {})
        rd = list(snaps.get(e["video_id"], [])) + [[h["t"], h["views"]] for h in hist.get(e["video_id"], [])]
        v24, v48 = views_at(rd, slot, 24), views_at(rd, slot, 48)
        ex = extra_v48.get(e["video_id"]) or {}
        v24 = v24 if v24 is not None else ex.get("v24")
        v48 = v48 if v48 is not None else ex.get("v48")
        age_h = (now - slot).total_seconds() / 3600
        r = ret.get(e["video_id"]) or {}
        tests = dict(m.get("tests") or {})
        if m.get("length_arm"):
            tests["length"] = m["length_arm"]
        if e.get("variant"):
            tests["hashtags"] = e["variant"]
        loc = slot.astimezone(tz)
        rows.append({
            "name": e["name"], "id": e["video_id"], "title": e.get("title") or m.get("title"), "slot": e["slot"],
            "age_h": round(age_h, 1), "v24": None if v24 is None else round(v24), "v48": None if v48 is None else round(v48),
            "views_now": (sorted(rd, key=lambda x: x[0])[-1][1] if rd else
                          max([x for x in (v24, v48) if x is not None], default=None)),
            "avp": r.get("avp"), "engaged": r.get("engaged"), "a_views": r.get("views"), "subs": r.get("subs"),
            "shares": r.get("shares"),
            "tests": tests,
            "feat": {k: v for k, v in {
                "kind": m.get("style"), "layout": _layout(m.get("layout")), "hook": (None if "hook" not in m else bool(m.get("hook"))),
                "captions": (None if "captions" not in m else bool((m.get("captions") or {}).get("words"))),
                "intro": m.get("intro"), "transition": m.get("transition"),
                "source": (m.get("credit") or {}).get("channel"), "hour": loc.strftime("%-I %p"),
                "day": loc.strftime("%a"), "seconds": (None if m.get("seconds") is None else ("under 15 s" if m["seconds"] < 15 else "15 s or more")),
            }.items() if isinstance(v, (str, bool, int, float))}})
    rows.sort(key=lambda r: r["slot"])
    return rows


# ---------------------------------------------------------------- judging a test
def judge(groups, seed=0, B=2000):
    """groups {arm: [views at 48 h, ...]} -> {state, p_best, shares, arms[...]}. See the module docstring."""
    arms = list(groups)
    k = len(arms)
    eq = {a: round(1 / k, 3) for a in arms}
    out = {"arms": [{"arm": a, "n": len(groups[a]), "median": _med(groups[a])} for a in arms]}
    if k < 2:
        return {**out, "state": "one arm", "p_best": None, "shares": eq}
    if min(len(v) for v in groups.values()) < N_LEAN:
        return {**out, "state": "collecting", "p_best": None, "shares": eq}
    rng = random.Random(seed)
    logs = {a: [math.log1p(max(0, x)) for x in groups[a]] for a in arms}
    wins = Counter()
    for _ in range(B):
        m = {a: median(rng.choices(logs[a], k=len(logs[a]))) + rng.random() * 1e-9 for a in arms}
        wins[max(arms, key=m.get)] += 1
    p = {a: wins[a] / B for a in arms}
    best = max(arms, key=p.get)
    n_min = min(len(v) for v in groups.values())
    state = ("winner" if p[best] >= P_WIN and n_min >= N_WIN else "leaning" if p[best] >= P_LEAN else "no clear winner yet")
    rest = max(0.0, 1 - FLOOR * k)
    shares = {a: round(FLOOR + rest * p[a], 3) for a in arms}
    return {**out, "state": state, "best": best, "p_best": {a: round(p[a], 3) for a in arms}, "shares": shares}


def tests_for(home, cfg):
    """{lever: {"arms": [..], "controlled": bool, "about": {arm: text}}} for every test this channel runs."""
    mc, pc = cfg.get("make") or {}, cfg.get("post") or {}
    T = {}
    for lever, t in (mc.get("tests") or {}).items():
        if lever.startswith("_") or not isinstance(t, dict) or not t.get("enabled"):
            continue
        arms = {a: v for a, v in (t.get("arms") or {}).items() if not a.startswith("_")}
        T[lever] = {"arms": list(arms), "about": arms, "controlled": True}
    lt = mc.get("length_test") or {}
    if lt.get("enabled") and lt.get("arms"):
        T["length"] = {"arms": list(lt["arms"]), "about": {a: f"{s} s" for a, s in lt["arms"].items()}, "controlled": False}
    if pc.get("variants"):
        T["hashtags"] = {"arms": [v["id"] for v in pc["variants"]], "about": {v["id"]: v.get("note", "") for v in pc["variants"]},
                         "controlled": False}
    return T


# ---------------------------------------------------------------- the read
NAMES = {"kind": "kind of clip", "layout": "layout", "hook": "hook line", "captions": "captions", "intro": "intro",
         "transition": "transition", "source": "source creator", "hour": "posting hour", "day": "day of the week",
         "seconds": "length"}


def _item(text, conf):
    return {"text": text, "conf": conf}


def patterns(scored, min_n=4):
    """Features where the best group's typical Short got 2x+ the worst's, each group 4+ Shorts. Not randomised."""
    out = []
    for f in NAMES:
        g = {}
        for r in scored:
            v = r["feat"].get(f)
            if v is not None:
                g.setdefault(str(v), []).append(r["v48"])
        g = {k: v for k, v in g.items() if len(v) >= min_n}
        if len(g) < 2:
            continue
        hi = max(g, key=lambda k: _med(g[k]))
        lo = min(g, key=lambda k: _med(g[k]))
        mh, ml = _med(g[hi]), _med(g[lo])
        if ml is not None and mh >= 2 * max(1, ml):
            out.append((mh / max(1, ml), f"{NAMES[f].capitalize()}: {hi} Shorts got {_fmt(mh)} at 48 h (typical, "
                                          f"{len(g[hi])} Shorts) against {_fmt(ml)} for {lo} ({len(g[lo])})."))
    return [t for _, t in sorted(out, reverse=True)[:3]]


def why_short(r, typ, avp_typ):
    """One sentence on why this Short did what it did, or None when it was ordinary."""
    if r["v48"] is None or not typ:
        return None
    ratio = r["v48"] / max(1, typ)
    if 1 / 3 < ratio < 3:
        return None
    big = ratio >= 3
    head = f"{_fmt(r['v48'])} views at 48 h, {ratio:.1f}x the typical Short" if big else \
        f"{_fmt(r['v48'])} views at 48 h, {('1/' + str(round(1 / max(ratio, 0.01))))} of the typical Short"
    if r.get("avp") is None or avp_typ is None:
        return head + ". Watch-through not in YouTube Analytics yet."
    if big:
        tail = (f"watched {_pct(r['avp'])} through (typical {_pct(avp_typ)}): people stayed, so YouTube kept showing it."
                if r["avp"] >= avp_typ else f"watched {_pct(r['avp'])} through (typical {_pct(avp_typ)}): it was shown widely "
                                            "even though people didn't stay longer than usual, so the topic or source pulled it.")
    else:
        tail = (f"watched {_pct(r['avp'])} through (typical {_pct(avp_typ)}): people who got it stayed, so YouTube showed it "
                "to few people. Look at the topic and the source, not the edit." if r["avp"] >= avp_typ else
                f"watched only {_pct(r['avp'])} through (typical {_pct(avp_typ)}): people left early. Look at the first seconds.")
    return f"{head}; {tail}"


def channel_read(rows, tests, cfg, prev_levers, market, proposals, now):
    """Build the report (sections of plain sentences) and the new lever shares."""
    public = rows
    scored = [r for r in rows if r["v48"] is not None and r["age_h"] >= 48]
    recent = scored[-30:]
    typ = _med([r["v48"] for r in recent])
    avps = [r["avp"] for r in recent if r.get("avp") is not None]
    avp_typ = _med(avps)
    eng = [r["engaged"] / r["a_views"] for r in recent if r.get("engaged") is not None and r.get("a_views")]
    eng_typ = _med(eng)
    S = {k: [] for k in ("numbers", "why", "tests", "changed", "market", "needs")}

    # what the numbers say
    known = [r["views_now"] for r in public if r["views_now"] is not None]
    S["numbers"].append(_item(f"{len(public)} Shorts public, {len(scored)} of them at least 48 hours old. " +
                              (f"{_fmt(sum(known))} views on them so far." if known else "Views not read yet."), "measured"))
    if scored:
        S["numbers"].append(_item(f"Typical Short: {_fmt(typ)} views 48 hours after going public " +
                                  (f"(median of the last {len(recent)})." if len(recent) > 1 else "(only 1 Short so far)."),
                                  "measured"))
        wk = [r["v48"] for r in scored if (now - _ts(r["slot"])).days < 9]
        wk0 = [r["v48"] for r in scored if 9 <= (now - _ts(r["slot"])).days < 16]
        if len(wk) >= 4 and len(wk0) >= 4:
            a, b = _med(wk0), _med(wk)
            S["numbers"].append(_item(f"Shorts that went public in the last week: typical {_fmt(b)} at 48 h, against "
                                      f"{_fmt(a)} the week before ({'up' if b > a else 'down' if b < a else 'flat'}).", "measured"))
        best = max(scored, key=lambda r: r["v48"])
        S["numbers"].append(_item(f"Best so far: \"{(best['title'] or best['name'])[:70]}\", {_fmt(best['v48'])} at 48 h.", "measured"))
    if avp_typ is not None:
        S["numbers"].append(_item(f"People who got a Short watched {_pct(avp_typ)} of it on average (typical; over 100% "
                                  f"means they let it loop)" + (f", and {eng_typ:.0%} of views counted as engaged." if eng_typ is not None else "."),
                                  "measured"))

    # why
    if len(scored) < MIN_SCORED:
        S["why"].append(_item(f"Too early to say why: {len(scored)} Short{'' if len(scored) == 1 else 's'} "
                              f"{'is' if len(scored) == 1 else 'are'} 48 hours old, and a read needs at least {MIN_SCORED}. "
                              "Until then each Short's views are noise.", "measured"))
    elif avp_typ is not None:
        if avp_typ >= 70:
            S["why"].append(_item(f"Watched well, shown to few: the typical Short is watched {_pct(avp_typ)} through, so people "
                                  "who get one stay. The limit is how many people YouTube shows them to, which comes down to "
                                  "the topic, the source, and whether YouTube counts the Short as original.", "guess"))
        elif avp_typ < 50:
            S["why"].append(_item(f"People leave early: the typical Short is watched only {_pct(avp_typ)} through. The first "
                                  "two seconds are where to work: a bigger picture, the action sooner, a line on screen.", "guess"))
        else:
            S["why"].append(_item(f"Watch-through is middling ({_pct(avp_typ)}). Both how many people see a Short and how "
                                  "long they stay have room to grow.", "guess"))
    if len(scored) >= MIN_SCORED:
        for r in scored[-20:]:
            w = why_short(r, typ, avp_typ)
            if w:
                S["why"].append(_item(f"\"{(r['title'] or r['name'])[:60]}\": {w}", "pattern"))
        for t in patterns(scored):
            S["why"].append(_item(t + " Not proof: these weren't assigned at random.", "pattern"))

    # tests
    levers, out_levers = [], {}
    for lever, t in tests.items():
        g = {a: [] for a in t["arms"]}
        for r in scored:
            a = r["tests"].get(lever)
            if a in g:
                g[a].append(r["v48"])
        j = judge(g, seed=hash_seed(lever, sum(len(v) for v in g.values())))
        rows_ = [{"arm": x["arm"], "about": t["about"].get(x["arm"], ""), "n": x["n"],
                  "median": None if x["median"] is None else round(x["median"]),
                  "share": j["shares"][x["arm"]] if t["controlled"] else None} for x in j["arms"]]
        levers.append({"lever": lever, "controlled": t["controlled"], "state": j["state"], "best": j.get("best"),
                       "p_best": j.get("p_best"), "arms": rows_})
        n_tot = sum(x["n"] for x in rows_)
        if j["state"] == "collecting":
            need = max(0, N_LEAN - min(x["n"] for x in rows_))
            txt = (f"{lever.capitalize()} test ({' vs '.join(t['arms'])}): {n_tot} Shorts scored; collecting until every arm has "
                   f"{N_LEAN} (about {need} more each). Arms stay even until then.")
        else:
            parts = ", ".join(f"{x['arm']} {_fmt(x['median'])} (n={x['n']})" for x in rows_)
            pb = j["p_best"][j["best"]]
            txt = (f"{lever.capitalize()} test: typical views at 48 h {parts}. {j['best']} has the best typical Short in "
                   f"{pb:.0%} of 2,000 resamples, so it is {j['state'] if j['state'] != 'leaning' else 'leaning ' + j['best']}.")
        S["tests"].append(_item(txt, "measured" if j["state"] in ("winner", "collecting") else "pattern"))
        if t["controlled"]:
            out_levers[lever] = {"shares": j["shares"], "state": j["state"], "best": j.get("best"),
                                 "updated": now.isoformat(timespec="minutes")}
            old = (prev_levers.get(lever) or {}).get("shares") or {}
            moved = [a for a in t["arms"] if abs(j["shares"][a] - old.get(a, 1 / len(t["arms"]))) >= 0.05]
            if moved:
                S["changed"].append(_item(f"{lever.capitalize()}: next Shorts' mix " + ", ".join(
                    f"{a} {old.get(a, 1 / len(t['arms'])):.0%} -> {j['shares'][a]:.0%}" for a in t["arms"]) + ".", "measured"))
    if not S["changed"]:
        S["changed"].append(_item("Nothing changed this run: no test has enough Shorts at 48 h to move the mix yet."
                                  if any(lv["state"] == "collecting" for lv in levers) or not levers else
                                  "Nothing moved by 5 points or more since the last run.", "measured"))

    # market
    for mk in market:
        S["market"].append(_item(mk, "measured"))
    for x in proposals:
        S["needs"].append(_item(x, "guess"))

    head = headline(public, scored, typ, avp_typ, levers)
    titles = {"numbers": "What the numbers say", "why": "Why (my read)", "tests": "Tests running",
              "changed": "What I changed", "market": "The market", "needs": "Needs you"}
    sections = [{"title": titles[k], "items": v} for k, v in S.items() if v]
    shorts = [{k: r[k] for k in ("name", "id", "title", "slot", "age_h", "v24", "v48", "views_now", "avp", "tests")}
              | {"why": why_short(r, typ, avp_typ)} for r in rows[-40:]]
    return {"headline": head, "sections": sections, "levers": levers, "typical_v48": typ, "typical_avp": avp_typ,
            "n_public": len(public), "n_scored": len(scored), "shorts": shorts}, out_levers


def hash_seed(*parts):
    return sum(ord(c) * (i + 1) for i, c in enumerate("|".join(map(str, parts)))) % (2 ** 31)


def headline(public, scored, typ, avp_typ, levers):
    if not public:
        return "Nothing public yet."
    if len(scored) < MIN_SCORED:
        known = [r["views_now"] for r in public if r["views_now"] is not None]
        return (f"Too early: {len(public)} Short{'s' if len(public) != 1 else ''} public, {len(scored)} at 48 h" +
                (f", {sum(known):,} views between them." if known else "."))
    h = f"Typical Short: {_fmt(typ)} views at 48 h"
    if avp_typ is not None:
        h += f", watched {_pct(avp_typ)} through"
    lean = [lv for lv in levers if lv["state"] in ("leaning", "winner")]
    if lean:
        h += "; " + ", ".join(f"{lv['lever']} {'won by' if lv['state'] == 'winner' else 'leaning'} {lv['best']}" for lv in lean)
    return h + "."


def market_lines(keys):
    scan = load_json(os.path.join(CODE, "data", "trends", "niche_scan.json"), {})
    out = []
    for k in keys:
        n = scan.get(k)
        if not n:
            continue
        top = n.get("top") or []
        secs = [t["secs"] for t in top if t.get("secs")]
        line = (f"{n.get('label', k)}: the top {n.get('n', len(top))} Shorts of the last {n.get('days', 30)} days have a "
                f"typical {_fmt(n.get('median_views'))} views")
        if n.get("small_median_views") is not None and n.get("small_share") is not None:
            line += f"; {n['small_share']:.0%} come from channels under 100K subscribers"
        if secs:
            line += f"; typical length {median(secs):.0f} s"
        out.append(line + f" (scan of {str(n.get('at', ''))[:10]}).")
        if top:
            t = max(top, key=lambda t: t.get("views") or 0)
            out.append(f"Biggest: \"{t['title'][:70]}\" ({t.get('channel')}, {_fmt(t.get('subs'))} subscribers): "
                       f"{_fmt(t.get('views'))} views" + (f", {t['secs']} s." if t.get("secs") else "."))
    return out


# ---------------------------------------------------------------- per channel
def run_channel(c, home, A, now, tz):
    import stats
    cfg = _cfg(home)
    led = load_json(_hp(home, "posted.json"), [])
    snaps = load_json(_hp(home, "analyst", "snapshots.json"), {})
    os.makedirs(_hp(home, "analyst"), exist_ok=True)
    ret_path = _hp(home, "analyst", "retention.json")
    ret = load_json(ret_path, {})
    errs = []
    if not OFFLINE and led:
        try:
            yt = stats.yt_for(home)
            if yt:
                snaps = snapshot(home, yt, led, now)
            else:
                errs.append("views not read: no posting login for this channel yet (python run.py <key> login)")
        except Exception as ex:
            errs.append(f"views not read this run: {str(ex)[:120]}")
        try:
            yta = stats.yta_for(home)
            pub = [e for e in led if e.get("video_id") and _ts(e["slot"]) <= now]
            if yta and pub:
                since = min(_ts(e["slot"]) for e in pub).date().isoformat()
                got = retention(yta, [e["video_id"] for e in pub][-400:], since)
                if got:
                    ret = {**ret, **got}
                    save_json(ret_path, ret)
        except Exception as ex:
            errs.append(f"retention not read this run: {str(ex)[:120]}")
    rows = shorts_table(home, led, snaps, {}, ret, now, tz)
    tests = tests_for(home, cfg)
    AC = cfg.get("analyst") or {}
    prev = load_json(_hp(home, "levers.json"), {})
    rep, levers = channel_read(rows, tests, cfg, prev, market_lines(AC.get("market") or []), AC.get("proposals") or [], now)
    if levers:
        save_json(_hp(home, "levers.json"), {**prev, **levers})
    rep.update({"key": c["key"], "name": c.get("name"), "updated": now.isoformat(timespec="minutes"), "errors": errs})
    save_json(_hp(home, "analyst.json"), rep)
    return rep


def run_all(only=None):
    import stats
    now = _now()
    out = load_json(os.path.join(stats.SITE, "analyst.json"), {})
    for c, home in stats.homes():
        if only and c["key"] != only:
            continue
        if (c.get("status") not in (None, "live") or not os.path.exists(_hp(home, "posted.json"))
                or (_cfg(home).get("analyst") or {}).get("skip")):
            continue
        try:
            rep = run_channel(c, home, {}, now, now.tzinfo)
            out[c["key"]] = rep
            log(f"analyst {c['key']}: {rep['headline']}")
        except Exception as ex:
            log(f"analyst {c['key']} failed: {str(ex)[:200]}")
    save_json(os.path.join(stats.SITE, "analyst.json"), out)
    return out


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    OFFLINE = "--offline" in sys.argv
    res = run_all(args[0] if args else None)
    for k, r in res.items():
        if args and k != args[0]:
            continue
        print(f"\n== {r.get('name') or k}: {r['headline']}")
        for s in r["sections"]:
            print(f"  {s['title']}")
            for it in s["items"]:
                print(f"    [{it['conf']}] {it['text']}")
