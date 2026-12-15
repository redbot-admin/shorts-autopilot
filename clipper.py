"""Clipper: turns videos into vertical Shorts under 60 s, learns from their views, and hands them to post.py.
One engine, one config per channel (channels/<key>/config.json). Run it through run.py:

    python run.py <key> ingest        # pick up new videos you dropped in channels/<key>/inbox/ (your own footage)
    python run.py <key> find [N]      # OPTIONAL, off by default: search YouTube and download up to N sources (yt-dlp)
    python run.py <key> make [N]      # cut up to N new Shorts into ready/ (+ manifest, cover frame)
    python run.py <key> remake NAME   # re-render one Short from its manifest (same cut, current settings)
    python run.py <key> learn         # the daily study: views at 48 h, compare, shift tomorrow's mix
    python run.py <key> claims        # unschedule any upload YouTube blocked (Content ID); nothing is deleted
    python run.py <key> daily         # learn, ingest, find, make, prune, claims, post (the scheduled job)
    python run.py <key> status

Sources. Two kinds:
  - "own": files in channels/<key>/inbox/. Your own footage is the strongest kind of content YouTube counts as
    original (docs/YOUTUBE-RULES.md). Nothing in inbox/ is ever deleted. A title can sit next to a video as
    <same name>.txt (first line); otherwise the file name becomes the title.
  - find.types: YouTube searches through yt-dlp. OFF by default (find.enabled false). Downloading and re-posting
    other people's videos breaks YouTube's terms, gets Content ID claims and blocks, and since 2026-10-01 YouTube
    gives less Shorts reach to channels that mostly re-upload other creators' videos. Read docs/YOUTUBE-RULES.md
    before turning it on.

The cut: the loudest sustained moment of the original sound, before_peak_s before it to after_peak_s after it;
sources shorter than whole_if_under_s are used whole. Original audio kept, loudness normalised. Vertical sources
fill the frame; horizontal ones sit full-width over a blurred copy of themselves. Every Short stays under
make.max_s (58 s): YouTube blocks claimed Shorts over 1 minute.
Captions (make.captions, optional): whisper.cpp on the cut's own sound, word timestamps, 1-3 words at a time,
burned in under the picture. Only when it is really speech in an allowed language; low-confidence results are
dropped. Skipped cleanly when whisper.cpp or its model is not installed.
"""
import datetime as dt
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import sys

HERE = os.environ.get("CHANNEL_HOME")
if not HERE:
    raise SystemExit("CHANNEL_HOME is not set. Run through run.py: python run.py <channel-key> <command>")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import numpy as np  # noqa: E402
import common  # noqa: E402
from common import CFG, FFMPEG, FFPROBE, YTDLP, VIDEO_EXT, load_json, log, p, save_json, views_at  # noqa: E402,F401

LABEL = os.path.basename(os.path.normpath(HERE))
PC_TITLES = (CFG.get("post") or {}).get("title_rule")
FC, MC, IC = CFG.get("find", {}), CFG.get("make", {}), CFG.get("inbox", {"enabled": True})
SEEN = p("data", "downloads.json")
W, H = 1080, 1920
NEVER = r"(?!x)x"   # a regex that matches nothing (default for optional exclude rules)


def kinds():
    """Every kind of source this channel has: 'own' (inbox) plus each find.types key when the finder is on."""
    out = ["own"] if IC.get("enabled", True) else []
    if FC.get("enabled"):
        out += [t for t in (FC.get("types") or {}) if t not in out]
    return out or ["own"]


# ---------------------------------------------------------------- own footage
def _inbox_title(path):
    side = os.path.splitext(path)[0] + ".txt"
    if os.path.exists(side):
        with open(side, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
        if first:
            return first[:100]
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"[_\s]+", " ", stem).strip()[:100]


def cmd_ingest():
    """New files in inbox/ become sources of kind 'own'. Files are only read, never moved or deleted."""
    if not IC.get("enabled", True):
        return 0
    d = p("inbox")
    os.makedirs(d, exist_ok=True)
    seen = load_json(SEEN, {})
    now = dt.datetime.now().isoformat(timespec="seconds")
    n = 0
    for dp, _, fns in os.walk(d):
        for fn in sorted(fns):
            path = os.path.join(dp, fn)
            if os.path.splitext(fn)[1].lower() not in VIDEO_EXT:
                continue
            sid = "own-" + common.source_id(path)
            if sid in seen:
                continue
            info = common.probe(path)
            rec = {"id": sid, "title": _inbox_title(path), "channel": "", "url": None, "type": "own", "own": True,
                   "query": "inbox", "checked": now, "file": os.path.relpath(path, HERE)}
            if not info:
                seen[sid] = dict(rec, status="skipped", reason="no video stream")
            elif not common.has_audio(path):
                seen[sid] = dict(rec, status="skipped", reason="no sound track (a silent Short is a wasted upload)")
            elif info["dur"] < IC.get("min_duration_s", 5):
                seen[sid] = dict(rec, status="skipped", reason=f"only {info['dur']:.1f}s long")
            else:
                floor = MC.get("min_mean_volume_db", -50)
                mv = common.mean_volume_db(path)
                if mv is not None and mv < floor:
                    seen[sid] = dict(rec, status="skipped", reason=f"audio is silent (mean volume {mv:.0f} dB)")
                else:
                    seen[sid] = dict(rec, status="downloaded", width=info["w"], height=info["h"], duration=info["dur"])
                    n += 1
                    log(f"{LABEL} ingest: {fn} ({info['w']}x{info['h']}, {info['dur']:.0f}s) as '{rec['title'][:60]}'")
    save_json(SEEN, seen)
    return n


# ---------------------------------------------------------------- find (optional, off by default)
def _search(q, n):
    try:
        return common.ytdlp_json(["--flat-playlist", f"ytsearch{n}:{q}"]).get("entries") or []
    except Exception as ex:
        log(f"{LABEL} find: search '{q}' failed: {ex}")
        return []


def cmd_find(max_n=None):
    from concurrent.futures import ThreadPoolExecutor
    if not FC.get("enabled"):
        log(f"{LABEL} find: off (find.enabled false); using inbox/ only")
        return 0
    max_n = max_n or FC.get("max_downloads_per_run", 8)
    seen = load_json(SEEN, {})
    keep, drop = re.compile(FC.get("title_must_match", ".")), re.compile(FC.get("title_exclude", NEVER))
    drop_ch = re.compile(FC.get("channel_exclude", NEVER))
    claimed = set(load_json(p("data", "claimed_channels.json"), {}))
    t_keep = {t: re.compile(x) for t, x in (FC.get("type_must_match") or {}).items()}
    t_drop = {t: re.compile(x) for t, x in (FC.get("type_exclude") or {}).items()}
    L = load_json(p("data", "learn.json"), {})
    qlists = {t: list(qs) + [q for q in (L.get("extra_queries") or {}).get(t, []) if q not in qs] for t, qs in FC["types"].items()}
    jobs = [(t, q) for t, qs in qlists.items() for q in qs]
    k = dt.date.today().toordinal()
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda tq: (tq, _search(tq[1], FC.get("results_per_query", 20))), jobs))
    now = dt.datetime.now().isoformat(timespec="seconds")
    per_type = {t: [] for t in FC["types"]}
    for (typ, q), entries in res:
        for e in entries:
            vid, title = e.get("id"), e.get("title") or ""
            if not vid or vid in seen or any(vid == r["id"] for r in per_type[typ]):
                continue
            ch = e.get("channel") or e.get("uploader") or ""
            dur = e.get("duration") or 0
            rec = {"id": vid, "title": title, "channel": ch, "url": f"https://www.youtube.com/watch?v={vid}",
                   "type": typ, "query": q, "checked": now, "duration": dur, "views": e.get("view_count")}
            why = ("title doesn't match find.title_must_match" if not keep.search(title) else "title excluded" if drop.search(title)
                   else f"title doesn't fit '{typ}'" if typ in t_keep and not t_keep[typ].search(title)
                   else f"title excluded for '{typ}'" if typ in t_drop and t_drop[typ].search(title)
                   else "excluded channel" if drop_ch.search(ch)
                   else "channel blocked one of our Shorts (Content ID)" if ch in claimed
                   else f"duration {dur}s" if dur and not (FC.get("min_duration_s", 60) <= dur <= FC.get("max_duration_s", 1200)) else None)
            if why:
                seen[vid] = dict(rec, status="skipped", reason=why)
            else:
                per_type[typ].append(rec)
    qscore = L.get("query_scores") or {}
    for typ, lst in per_type.items():   # most-viewed first; queries whose Shorts did best go first (learn.json), rest rotate daily
        qs = qlists[typ]
        if not qs:
            continue
        start = k % len(qs)
        known = [qscore[q] for q in qs if q in qscore]
        neutral = sorted(known)[len(known) // 2] if known else 0
        rot = {q: (i - start) % len(qs) for i, q in enumerate(qs)}
        order_q = sorted(qs, key=lambda q: (-(qscore.get(q, neutral)), rot[q]))
        rank = {q: i for i, q in enumerate(order_q)}
        by_q = {}
        for r in sorted(lst, key=lambda r: -(r.get("views") or 0)):
            by_q.setdefault(r["query"], []).append(r)
        per_type[typ] = [r for tier in itertools.zip_longest(*(by_q[q] for q in sorted(by_q, key=rank.get))) for r in tier if r]
    order = weighted_interleave(per_type, L.get("shares"))   # type mix from learn.json (equal until there's data)
    log(f"{LABEL} find: {len(order)} new candidates ({', '.join(f'{t} {len(v)}' for t, v in per_type.items())})")
    os.makedirs(p("library"), exist_ok=True)
    os.makedirs(p("data", "dl-tmp"), exist_ok=True)
    n = 0
    for rec in order:
        if n >= max_n:
            break
        if common.free_gb() < FC.get("min_free_gb", 25):
            log(f"{LABEL} find: stopping, only {common.free_gb():.0f} GB free")
            break
        try:
            info = common.ytdlp_json(["--no-playlist", rec["url"]])
        except Exception as ex:
            seen[rec["id"]] = dict(rec, status="error", reason=str(ex)[:200])
            continue
        b = common.best_video(info)
        if not b:
            seen[rec["id"]] = dict(rec, status="skipped", reason="no video formats")
            continue
        w, h = b.get("width") or 0, b["height"]
        need = FC.get("min_height_vertical", 1280) if h > w else FC.get("min_height_horizontal", 1080)
        rec.update(width=w, height=h, channel_url=info.get("channel_url"), upload_date=info.get("upload_date"),
                   license=info.get("license"), channel=info.get("channel") or rec["channel"],
                   channel_followers=info.get("channel_follower_count"))
        big = FC.get("max_channel_followers")
        if big and (rec["channel_followers"] or 0) > big:   # big creators usually have Content ID
            seen[rec["id"]] = dict(rec, status="skipped", reason=f"channel too big ({rec['channel_followers']:,} subs): likely Content ID")
            continue
        if drop_ch.search(rec["channel"] or "") or rec["channel"] in claimed:
            seen[rec["id"]] = dict(rec, status="skipped", reason="excluded or claimed channel")
            continue
        if h < need:
            seen[rec["id"]] = dict(rec, status="skipped", reason=f"only {w}x{h}")
            continue
        cap = "[height<=1920]" if h > w else "[height<=1080]"
        out = os.path.join(p("data", "dl-tmp"), "%(id)s.%(ext)s")
        r = subprocess.run([YTDLP, "--no-warnings", "--no-playlist", "-f",
                            f"bv*{cap}[filesize<{FC.get('max_file_mb', 600)}M]+ba/bv*{cap}+ba/b{cap}",
                            "--merge-output-format", "mp4", "--no-part", "--no-mtime", "-o", out, rec["url"]],
                           capture_output=True, text=True, timeout=1800)
        files = [f for f in os.listdir(p("data", "dl-tmp")) if f.startswith(rec["id"] + ".")]
        if r.returncode or not files:
            for f in files:
                os.remove(os.path.join(p("data", "dl-tmp"), f))
            seen[rec["id"]] = dict(rec, status="error", reason=((r.stderr or "no file").strip()[-200:]))
            continue
        safe = re.sub(r"[^\w .,()\[\]+-]", "", rec["title"])[:80].strip() or rec["id"]
        d = p("library", rec["type"])
        os.makedirs(d, exist_ok=True)
        dest = os.path.join(d, f"{safe} [{rec['id']}].mp4")
        os.replace(os.path.join(p("data", "dl-tmp"), files[0]), dest)
        if not _has_audio(dest):
            os.remove(dest)
            seen[rec["id"]] = dict(rec, status="skipped", reason="no sound track")
            continue
        n += 1
        seen[rec["id"]] = dict(rec, status="downloaded", file=os.path.relpath(dest, HERE))
        log(f"{LABEL} find: {rec['type']}: {w}x{h} '{rec['title'][:60]}' ({rec['channel']})")
        save_json(SEEN, seen)
    save_json(SEEN, seen)
    return n


# ---------------------------------------------------------------- make
def _has_audio(path):
    return common.has_audio(path)


def _probe(path):
    j = json.loads(subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=width,height,r_frame_rate:stream_side_data=rotation:format=duration", "-of", "json", path],
                                  capture_output=True, text=True).stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    w, h = s.get("width") or 0, s.get("height") or 0
    rot = abs(int(next((x.get("rotation", 0) for x in s.get("side_data_list", []) if "rotation" in x), 0) or 0))
    if rot in (90, 270):
        w, h = h, w
    num, den = (s.get("r_frame_rate") or "30/1").split("/")
    return w, h, float(num) / float(den or 1), float(j.get("format", {}).get("duration") or 0)


def loudness(path, step=0.25):
    """Short-term loudness (dB) every `step` s of the original sound."""
    sr = 8000
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    hop = int(sr * step)
    n = len(a) // hop
    if not n:
        return np.zeros(0)
    rms = np.sqrt((a[:n * hop].reshape(n, hop) ** 2).mean(1) + 1e-9)
    return 20 * np.log10(rms)


def pick_moment(path, dur, target=None):
    """(start, end, peak) of the Short in source seconds. target (s) overrides make.clip_target_s for the length test,
    keeping the same before/after split around the peak."""
    whole, mx = MC.get("whole_if_under_s", 45), MC.get("max_s", 58)
    db = loudness(path)
    step = 0.25
    if len(db) < 8:
        return 0.0, min(dur, mx), None
    win = max(1, int(2.0 / step))                       # sustained 2 s, so a single bang or whistle doesn't win
    sm = np.convolve(db, np.ones(win) / win, mode="same")
    head = int((1.5 if dur <= 60 else 5.0) / step)       # ignore intros and, on longer videos, the end screen
    tail = int((1.5 if dur <= 60 else min(20.0, max(10.0, 0.08 * dur))) / step)
    sm[:head] = -120
    sm[-tail:] = -120
    peak = float(np.argmax(sm) * step)
    if dur <= whole:
        return 0.0, min(dur, mx), peak
    tgt = target or MC.get("clip_target_s", 20)
    bef, aft = MC.get("before_peak_s", 13), MC.get("after_peak_s", 7)
    k = tgt / max(1.0, bef + aft)
    a = max(0.0, peak - bef * k)
    b = min(dur, peak + aft * k)
    if b - a < tgt:                                      # near an edge: keep the full length
        a, b = (0.0, min(dur, tgt)) if a == 0 else (max(0.0, b - tgt), b)
    return round(a, 2), round(min(b, a + mx), 2), round(peak, 2)


# ---------------------------------------------------------------- captions
_CC = MC.get("captions") or {}
WHISPER = _CC.get("whisper_bin") or shutil.which("whisper-cli") or "/opt/homebrew/bin/whisper-cli"
WMODEL = os.path.expanduser(_CC.get("model") or os.environ.get("WHISPER_MODEL") or "~/whisper-models/ggml-large-v3-turbo.bin")
FONT_CANDIDATES = [MC.get("font"), "/System/Library/Fonts/Supplemental/Arial Black.ttf",
                   "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"]
CAP_FONT = next((f for f in FONT_CANDIDATES if f and os.path.exists(f)), None)
JUNK = re.compile(r"thank(s| you) for watching|subscribe|subtitles? by|amara\.org|transcript", re.I)


def _font(size):
    from PIL import ImageFont
    if CAP_FONT:
        return ImageFont.truetype(CAP_FONT, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:   # older Pillow
        return ImageFont.load_default()


def transcribe(src, a, b):
    """Words spoken in src[a:b] as [(start, end, word)] relative to a, plus a note. [] when it isn't clear speech
    or when whisper.cpp / its model isn't installed."""
    cc = MC.get("captions") or {}
    if not cc.get("enabled"):
        return [], "captions off"
    if not os.path.exists(WMODEL) or not (shutil.which(WHISPER) or os.path.exists(WHISPER)):
        return [], "captions skipped (whisper.cpp or its model not installed, see docs/SETUP.md)"
    tmp = p("data", "cap-tmp")
    os.makedirs(tmp, exist_ok=True)
    wav, base = os.path.join(tmp, "a.wav"), os.path.join(tmp, "t")
    subprocess.run([FFMPEG, "-v", "error", "-y", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src, "-vn", "-ac", "1",
                    "-ar", "16000", "-c:a", "pcm_s16le", wav], check=True)
    if os.path.exists(base + ".json"):
        os.remove(base + ".json")
    r = subprocess.run([WHISPER, "-m", WMODEL, "-f", wav, "-l", "auto", "-ml", "1", "-sow", "-ojf", "-of", base,
                        "-np", "-nt"], capture_output=True, text=True, timeout=900)
    if r.returncode or not os.path.exists(base + ".json"):
        return [], f"whisper failed: {(r.stderr or '').strip()[-120:]}"
    j = json.load(open(base + ".json", encoding="utf-8", errors="replace"))
    lang = (j.get("result") or {}).get("language")
    if lang not in cc.get("languages", ["en"]):
        return [], f"language {lang}, no captions"
    words, probs = [], []
    for seg in j.get("transcription", []):
        t = seg.get("text", "").strip()
        toks = [x for x in seg.get("tokens", []) if not x.get("text", "").startswith("[_")]
        if not t or re.fullmatch(r"[\[(*♪].*|[^\w]+", t):
            continue
        probs += [x.get("p", 0) for x in toks]
        words.append((seg["offsets"]["from"] / 1000, seg["offsets"]["to"] / 1000, t))
    text = " ".join(w for _, _, w in words)
    mean_p = sum(probs) / len(probs) if probs else 0
    if len(words) < cc.get("min_words", 4) or mean_p < cc.get("min_confidence", 0.55) or JUNK.search(text):
        return [], f"not clear speech ({len(words)} words, confidence {mean_p:.2f})"
    return words, f"{len(words)} words, {lang}, confidence {mean_p:.2f}"


def source_title(t, channel=""):
    """The source's own title with hashtags, a trailing '| Channel' credit, quality tags and < > removed.
    Nothing is added or reworded."""
    import unicodedata
    t = unicodedata.normalize("NFKC", t or "")          # full-width characters -> plain characters
    t = re.sub(r"#\w+", " ", t)
    t = re.sub(r"\s*[\[(](HD|4K|8K|1080p|60fps|Full HD)[\])]\s*", " ", t, flags=re.I)
    if channel:
        t = re.sub(r"\s*(?:[|•\-–—]|\bby\b)\s*" + re.escape(channel) + r"\s*$", "", t, flags=re.I)
        t = re.sub(r"\s*\(\s*" + re.escape(channel) + r"\s*\)\s*$", "", t, flags=re.I)
    t = re.sub(r"[<>]", "", t)
    t = re.sub(r"\s*[|\-–—]\s*(HD|4K|8K|1080p|60fps|Full HD)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s{2,}", " ", t).strip(" |-–—•:")
    return t[:100].rstrip(" |-–—•:")


EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍⬀-⯿]")


def hook_text(title, max_chars=60):
    """A hook line at the top, taken ONLY from the source's own title (cleaned): the whole title if it is short,
    else its first part (split at | - :), else the title without its (...) parts. Nothing is reworded; if it can't
    be shortened without rewording, there is no hook."""
    import unicodedata
    t = EMOJI.sub(" ", unicodedata.normalize("NFKC", title or ""))
    t = re.sub(r"\s+([\"'])(?=[\s.,!?)]|$)", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" |-–—•:")
    t = re.sub(r"\s*[|\-–—]\s*(HD|4K|8K|1080p|60fps|Full HD)\s*$", "", t, flags=re.I)
    if not re.search(r"[A-Za-z]", t):
        return None
    if len(t) <= max_chars:
        return t
    parts = [x.strip() for x in re.split(r"\s+[|•–—\-]\s+|:\s+", t) if x.strip()]
    if parts and len(parts[0].split()) >= 3 and len(parts[0]) <= max_chars:
        return parts[0]
    nop = re.sub(r"\s*\([^)]*\)", "", t).strip()
    if len(nop) <= max_chars:
        return nop
    return None


def _hook_png(text, path):
    from PIL import Image, ImageDraw
    size, maxw = 64, 900

    def wrap(f):
        lines, cur = [], ""
        for w in text.split():
            if cur and ImageDraw.Draw(Image.new("RGB", (1, 1))).textlength(cur + " " + w, font=f) > maxw:
                lines.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        return lines + [cur]
    f = _font(size)
    lines = wrap(f)
    while len(lines) > 3 and size > 40:
        size -= 4
        f = _font(size)
        lines = wrap(f)
    d0 = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lh = int(size * 1.22)
    tw = max(d0.textlength(x, font=f) for x in lines)
    bw, bh = int(tw + 64), lh * len(lines) + 40
    img = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(((W - bw) // 2, 0, (W + bw) // 2, bh), radius=22, fill=(255, 255, 255, 245))
    for i, x in enumerate(lines):
        d.text(((W - d.textlength(x, font=f)) / 2, 18 + i * lh), x, font=f, fill=(18, 18, 20))
    img.save(path)
    return bh


def snap_to_sentences(src, a, b, dur):
    """If people are talking, move the cut so it starts on a sentence start and ends on a sentence end
    (at most snap_s either way, never past make.max_s). Unchanged when it isn't clear speech."""
    cc = MC.get("captions") or {}
    sn = cc.get("snap_s", 6)
    if not sn or not cc.get("enabled"):
        return a, b
    wa, wb = max(0.0, a - sn), min(dur, b + sn)
    words, _ = transcribe(src, wa, wb)
    if not words:
        return a, b
    words = [(s + wa, e + wa, t) for s, e, t in words]
    ends = [i for i, w in enumerate(words) if re.search(r"[.!?]$", w[2])]
    starts = [0 if wa == 0 else None] + [i + 1 for i in ends if i + 1 < len(words)]
    starts = [i for i in starts if i is not None]
    na = min((words[i][0] for i in starts if abs(words[i][0] - a) <= sn), key=lambda t: abs(t - a), default=a)
    na = max(0.0, na - 0.15)
    mx = MC.get("max_s", 58)
    nb = min((words[i][1] for i in ends if abs(words[i][1] - b) <= sn and words[i][1] - na <= mx - 0.5 and words[i][1] > na + 5),
             key=lambda t: abs(t - b), default=min(b, na + mx))
    nb = min(dur, nb + 0.35)
    return round(na, 2), round(nb, 2)


def _chunks(words, max_words=3, max_chars=20):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or len(" ".join(x[2] for x in cur + [w])) > max_chars or w[0] - cur[-1][1] > 0.6):
            out.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.!?,]$", w[2]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    res = []
    for i, c in enumerate(out):
        s, e = c[0][0], c[-1][1]
        if i + 1 < len(out) and out[i + 1][0][0] - e < 0.35:
            e = out[i + 1][0][0]          # no flicker between back-to-back chunks
        res.append((s, max(e, s + 0.25), " ".join(x[2] for x in c)))
    return res


def _caption_png(text, path):
    from PIL import Image, ImageDraw
    size = 74
    f = _font(size)
    d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    while d.textlength(text, font=f) > 960 and size > 40:
        size -= 4
        f = _font(size)
    l, t, r, bt = d.textbbox((0, 0), text, font=f, stroke_width=8)
    img = Image.new("RGBA", (W, bt - t + 24), (0, 0, 0, 0))
    ImageDraw.Draw(img).text(((W - (r - l)) / 2 - l, 12 - t), text, font=f, fill="white", stroke_width=8, stroke_fill="black")
    img.save(path)
    return img.size[1]


FRAMES = {"zoom": (0.8, "horizontal zoomed 4:5, follows the action"),
          "fill": (9 / 16, "horizontal full screen 9:16, follows the action")}


def _gray_full(path, a, b, fps=4, w=192):
    """Small grey frames of path[a:b], whole frame (no crop), as (frames (n, h, w) float32, source w, source h)."""
    sw, sh, _, _ = _probe(path)
    h = max(2, int(round(w * sh / max(1, sw) / 2) * 2))
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", path, "-vf",
                          f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (w * h)
    fr = np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, h, w).astype(np.float32) if n else np.zeros((0, h, w))
    return fr, sw, sh


def track_crop(src, a, b, ar, fps=4, pull=0.6):
    """Where a crop of aspect `ar` (width/height, full source height) should sit, 4 times a second, so it follows
    the action: the column centre of frame-to-frame change (minus the frame's median change, so a camera pan doesn't
    count), pulled `pull` of the way from the centre, median-filtered and smoothed forwards and backwards (no lag).
    Returns ([(t, x_left_px), ...], crop width px). Sources often keep the action centred, hence the pull to centre."""
    fr, sw, sh = _gray_full(src, a, b, fps)
    cw = min(sw, int(sh * ar) // 2 * 2)
    half = cw / max(1, sw) / 2
    if not len(fr) or half >= 0.5:
        return [(0.0, (sw - cw) / 2)], cw
    xs = [0.5]
    for i in range(1, len(fr)):
        d = np.abs(fr[i] - fr[i - 1])
        d = np.maximum(d - np.median(d), 0)
        col = d.sum(axis=0) ** 2
        if col.sum() < 1e-3:
            xs.append(xs[-1])
            continue
        c = float((col * (np.arange(fr.shape[2]) + 0.5)).sum() / col.sum() / fr.shape[2])
        xs.append(0.5 + pull * (c - 0.5))
    xs = np.array(xs)
    pad = np.pad(xs, 2, mode="edge")
    xs = np.array([np.median(pad[i:i + 5]) for i in range(len(xs))])
    for _ in range(2):
        for i in range(1, len(xs)):
            xs[i] = xs[i - 1] + 0.2 * (xs[i] - xs[i - 1])
        xs = xs[::-1]
    xs = np.clip(xs, half, 1 - half)
    return [(round(i / fps, 2), round(float((x - half) * sw), 1)) for i, x in enumerate(xs)], cw


def x_expr(pts):
    """ffmpeg expression for a piecewise-linear x(t) through pts [(t, x)], held flat after the last point."""
    e = f"{pts[-1][1]:.1f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
        e = f"if(lt(t,{t1:.2f}),{x0:.1f}+({x1 - x0:.1f})*(t-{t0:.2f})/{max(0.01, t1 - t0):.2f},{e})"
    return e


def pick_arm(lever, name):
    """A/B test arm for one Short (config make.tests.<lever>.arms). Random, weighted by data/levers.json (written by
    analyst.py from views at 48 h), seeded by the Short's name so a remake gets the same arm, and drawn separately per
    test so two tests never move in lock-step. None when the test is off."""
    t = (MC.get("tests") or {}).get(lever) or {}
    arms = [x for x in (t.get("arms") or {}) if not x.startswith("_")]
    if not t.get("enabled") or not arms:
        return None
    sh = ((load_json(p("data", "levers.json"), {}).get(lever) or {}).get("shares")) or {}
    w = [max(0.0, float(sh[x])) if x in sh else 1.0 / len(arms) for x in arms]
    if sum(w) <= 0:
        w = [1.0] * len(arms)
    r = random.Random(f"{name}:{lever}").random() * sum(w)
    for x, wx in zip(arms, w):
        r -= wx
        if r < 0:
            return x
    return arms[-1]


def render(src, a, b, out, words=None, hook=None, frame="blur", cam=None):
    """frame (horizontal sources only): "blur" = whole picture over a blurred copy; "zoom"/"fill" = a 4:5 or 9:16
    crop that follows the action (track_crop), zoom over the blurred copy, fill edge to edge; "stack" = a streamer's
    facecam box cam [x, y, w, h] (source pixels) full width on top, the middle of the gameplay below it."""
    w, h, fps, _ = _probe(src)
    fps = min(round(fps) or 30, MC.get("fps_max", 60))
    vertical = h >= w * 1.5
    label = "vertical" if vertical else "horizontal over blur"
    if vertical:         # vertical: fill
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={fps}"
        fc = f"[0:v]{vf}[v0]"
        cap_y = int(H * 0.66)
        band = H
    elif frame == "stack" and cam:  # streamer clip: facecam on top, gameplay below
        cx, cy, cwid, chei = (int(v) for v in cam)
        camh = int(round(W * chei / max(1, cwid) / 2) * 2)
        gh = H - camh
        gw = min(w, int(h * W / gh) // 2 * 2)
        fc = (f"[0:v]split[c][g];[c]crop={cwid}:{chei}:{cx}:{cy},scale={W}:{camh}[cam];"
              f"[g]crop={gw}:{h // 2 * 2}:{(w - gw) // 2}:0,scale={W}:{gh}[game];[cam][game]vstack,setsar=1,fps={fps}[v0]")
        label, band = "stack: facecam on top, gameplay below", H
        cap_y = int(H * 0.70)
    elif frame in FRAMES:  # horizontal, cropped to follow the action
        ar, label = FRAMES[frame]
        pts, cw = track_crop(src, a, b, ar)
        band = min(H, int(round(W * h / max(1, cw) / 2) * 2))
        crop = f"crop={cw}:{h // 2 * 2}:'{x_expr(pts)}':0"
        if band >= H:
            fc = f"[0:v]{crop},scale={W}:{H},setsar=1,fps={fps}[v0]"
        else:
            fc = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,"
                  f"eq=brightness=-0.12[bg];[b]{crop},scale={W}:{band}[fg];[bg][fg]overlay=0:(H-h)/2,setsar=1,fps={fps}[v0]")
        cap_y = min(int(H * 0.80), (H + band) // 2 + 70)
    else:                # horizontal/square: full width over a blurred copy
        fc = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,"
              f"eq=brightness=-0.12[bg];[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={fps}[v0]")
        band = int(W * h / max(1, w))
        cap_y = min(int(H * 0.80), (H + band) // 2 + 70)
    inputs, last = [], "v0"
    if hook:
        os.makedirs(p("data", "cap-tmp"), exist_ok=True)
        hp = p("data", "cap-tmp", "hook.png")
        hh = _hook_png(hook, hp)
        top = 250 if vertical else max(230, (H - band) // 2 - 60 - hh)
        inputs += ["-loop", "1", "-i", hp]
        fc += f";[v0][1:v]overlay=0:{top}:shortest=1[vh]"
        last = "vh"
    base_i = 2 if hook else 1
    for i, (s, e, text) in enumerate(_chunks(words or [])):
        os.makedirs(p("data", "cap-tmp"), exist_ok=True)
        png = p("data", "cap-tmp", f"c{i:03d}.png")
        ph = _caption_png(text, png)
        inputs += ["-i", png]
        fc += f";[{last}][{i + base_i}:v]overlay=0:{cap_y - ph // 2}:enable='between(t,{s:.2f},{e:.2f})'[v{i + 1}]"
        last = f"v{i + 1}"
    af = f"{MC.get('loudnorm', 'loudnorm=I=-14:TP=-1.5:LRA=11')},aresample=48000"
    cmd = [FFMPEG, "-v", "error", "-y", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src, *inputs, "-filter_complex", fc,
           "-map", f"[{last}]", "-map", "0:a:0", "-af", af, "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-300:])
    return label


def verify(path):
    """Problems that stop a Short from ever being posted: wrong size, wrong length, no sound, silent sound."""
    probs = []
    w, h, _, d = _probe(path)
    if (w, h) != (W, H):
        probs.append(f"size {w}x{h}")
    if d >= 60 or d < 5:
        probs.append(f"length {d:.1f}s")
    if not _has_audio(path):
        probs.append("no audio")
    else:
        mv = common.mean_volume_db(path)
        if mv is not None and mv < MC.get("min_mean_volume_db", -50):
            probs.append(f"audio is silent (mean {mv:.0f} dB)")
    return probs


def _name_taken(name):
    """True when this Short name already has a file or a reservation."""
    for d in ("ready", "data/manifests", "review"):
        base = p(*d.split("/"))
        if not os.path.isdir(base):
            continue
        for fn in os.listdir(base):
            if fn.startswith(name + ".") or fn.startswith("." + name + "."):
                return True
    return False


def next_name():
    """Next Short name for today. The reservation file is created with O_EXCL, so two makes cannot take the same one."""
    day = dt.date.today().isoformat()
    pre = MC.get("prefix", "CL")
    os.makedirs(p("ready"), exist_ok=True)
    for n in range(1, 1000):
        name = f"{pre}_{day}_{n:02d}"
        if _name_taken(name):
            continue
        flag = p("ready", "." + name + ".lock")
        try:
            fd = os.open(flag, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        return name
    raise RuntimeError(f"no free Short name on {day}")


def _title_for(r):
    """The Short's title under post.title_rule. "source": the source's own title (for your own footage: the
    inbox .txt or file name). Anything else: no per-video title (post.py then uses post.titles)."""
    if PC_TITLES != "source":
        return None
    return source_title(r["title"], r.get("channel") or "") or None


def cmd_make(max_n=10):
    os.makedirs(p("data", "manifests"), exist_ok=True)
    os.makedirs(p("ready"), exist_ok=True)
    seen = load_json(SEEN, {})
    used = {m.get("source_id") for f in os.listdir(p("data", "manifests")) if f.endswith(".json")
            for m in [load_json(p("data", "manifests", f), {})]}
    drop_ch, drop_t = re.compile(FC.get("channel_exclude", NEVER)), re.compile(FC.get("title_exclude", NEVER))
    todo = [r for r in seen.values() if r.get("status") == "downloaded" and r["id"] not in used
            and os.path.exists(os.path.join(HERE, r["file"]))]
    claimed = set(load_json(p("data", "claimed_channels.json"), {}))
    for r in [r for r in todo if not r.get("own") and (drop_ch.search(r.get("channel") or "") or drop_t.search(r.get("title") or "")
              or r.get("channel") in claimed)]:
        seen[r["id"]].update(status="skipped", reason="excluded by current config (re-checked at make)")
        todo.remove(r)
    todo.sort(key=lambda r: r["checked"])
    by_type = {}
    for r in todo:
        by_type.setdefault(r["type"], []).append(r)
    todo = weighted_interleave(by_type, load_json(p("data", "learn.json"), {}).get("shares"))
    made = 0
    for r in todo[:max_n]:
        src = os.path.join(HERE, r["file"])
        _, _, _, dur = _probe(src)
        arm, target = length_arm()
        a, b, peak = pick_moment(src, dur, target)
        name = next_name()
        out = p("ready", name + ".mp4")
        try:
            a, b = snap_to_sentences(src, a, b, dur)
            a, b, loop_diff = loop_snap(src, a, b, dur)
            words, cap_note = transcribe(src, a, b)
            hook_arm, frame = pick_arm("hook", name), pick_arm("layout", name) or MC.get("frame")
            cam = (MC.get("stack") or {}).get(r["type"])
            hook = (hook_text(source_title(r["title"], r.get("channel") or ""))
                    if (MC.get("hook") or {}).get("enabled") and hook_arm != "off" else None)
            layout = render(src, a, b, out, words, hook, frame or "blur", cam)
            # a test arm counts only when the Short really got it (no hook text possible, or a vertical source that
            # is never cropped, leaves that Short out of that test)
            tests = {k: v for k, v in (("hook", hook_arm if (hook_arm == "off" or hook) else None),
                                       ("layout", frame if not layout.startswith("vertical") else None)) if v}
            probs = verify(out)
        except Exception as ex:
            probs, layout, words, cap_note, hook, loop_diff, tests = [f"render error: {ex}"], None, [], "", None, None, {}
        if probs:
            log(f"{LABEL} make: {r['id']} failed: {'; '.join(probs)}")
            if os.path.exists(out):
                os.remove(out)
            seen[r["id"]]["status"] = "make failed"
            seen[r["id"]]["reason"] = "; ".join(probs)[:200]
            continue
        thumb_at = max(0.0, min((peak if peak is not None else a + 2) - a - 1.0, b - a - 0.5))
        subprocess.run([FFMPEG, "-v", "error", "-y", "-ss", f"{thumb_at:.2f}", "-i", out, "-frames:v", "1", "-q:v", "2",
                        p("ready", name + ".jpg")], capture_output=True)
        if os.path.exists(p("ready", name + ".jpg")):
            shutil.copyfile(p("ready", name + ".jpg"), p("ready", name + "_thumb.jpg"))
        own = bool(r.get("own"))
        m = {"name": name, "style": r["type"], "style_note": (FC.get("type_notes") or {}).get(r["type"]),
             "made": dt.datetime.now().isoformat(timespec="seconds"), "source_id": r["id"], "source": r["title"],
             "source_path": r["file"], "source_views": r.get("views"), "query": r.get("query"), "own": own,
             "credit": None if own else {"channel": r.get("channel"), "url": r.get("url"), "title": r["title"]},
             "start_s": a, "end_s": b, "peak_s": peak, "seconds": round(b - a, 2), "layout": layout,
             "captions": {"words": len(words), "note": cap_note, "text": " ".join(x[2] for x in words)[:600]},
             "hook": hook, "length_arm": arm, "loop_diff": loop_diff, "tests": tests, "title": _title_for(r),
             "frame": frame, "cam": cam,
             "check": "1080x1920, under 60 s, has sound that isn't silent; cut around the loudest sustained moment"}
        save_json(p("data", "manifests", name + ".json"), m)
        seen[r["id"]]["status"] = "used"
        made += 1
        log(f"{LABEL} make: {name} ({r['type']}, {layout}, captions: {cap_note}) {a:.1f}-{b:.1f}s of "
            f"'{r['title'][:50]}'" + ("" if own else f" ({r.get('channel')})"))
    save_json(SEEN, seen)
    return made


def cmd_status():
    seen = load_json(SEEN, {})
    from collections import Counter
    print("sources:", dict(Counter((r.get("type"), r.get("status")) for r in seen.values())))
    ready = sorted(f for f in os.listdir(p("ready")) if f.endswith(".mp4")) if os.path.isdir(p("ready")) else []
    for f in ready:
        m = load_json(p("data", "manifests", f[:-4] + ".json"), {})
        print(f"  {f}  {m.get('style'):<8} {m.get('seconds')}s  {m.get('layout')}  {m.get('source', '')[:55]!r}")


def _frames(path, a, b, fps=6, w=48):
    """Small grey frames of path[a:b] as a float array (n, h, w)."""
    h = int(w * 16 / 9)
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", path, "-vf",
                          f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw[:n * w * h], np.uint8).reshape(n, h, w).astype(np.float32) if n else np.zeros((0, h, w))


def loop_snap(src, a, b, dur, search=None):
    """make.loop (optional): move the END of the cut, within +-search s, to the frame that looks most like the first
    frame, so the Short flows back into its start. Returns (a, new_b, diff) with diff = mean abs pixel difference
    (0-255; lower is smoother)."""
    lp = MC.get("loop") or {}
    if not lp.get("enabled"):
        return a, b, None
    search = search or lp.get("search_s", 3.0)
    fps = 6
    first = _frames(src, a, a + 0.5, fps)
    lo, hi = max(a + 6, b - search), min(dur, b + search, a + MC.get("max_s", 58))
    if not len(first) or hi <= lo:
        return a, b, None
    cand = _frames(src, lo, hi, fps)
    if not len(cand):
        return a, b, None
    d = np.abs(cand - first[0]).mean(axis=(1, 2))
    i = int(np.argmin(d))
    return a, round(lo + i / fps, 2), round(float(d[i]), 1)


def length_arm():
    """Length test (make.length_test {"arms": {"short": 12, "standard": 20}}): which arm the next Short uses, picked so
    the arms' counts follow learn.json "length_shares" (equal until learning has data). (None, None) when off."""
    lt = MC.get("length_test") or {}
    arms = lt.get("arms") or {}
    if not lt.get("enabled") or not arms:
        return None, None
    sh = load_json(p("data", "learn.json"), {}).get("length_shares") or {}
    made = {a: 0 for a in arms}
    if os.path.isdir(p("data", "manifests")):
        for f in os.listdir(p("data", "manifests")):
            if f.endswith(".json"):
                a = load_json(p("data", "manifests", f), {}).get("length_arm")
                if a in made:
                    made[a] += 1
    tot = sum(made.values()) + 1
    w = {a: float(sh.get(a) or 1.0) for a in arms}
    ws = sum(w.values())
    arm = max(arms, key=lambda a: w[a] / ws * tot - made[a])
    return arm, float(arms[arm])


def weighted_interleave(groups, shares=None):
    """Merge per-type lists so each type's share of the result follows `shares` (equal when None). Picks, each step,
    the type furthest below its share: with shares {a: .6, b: .4} the order runs a b a a b a b ..."""
    groups = {t: list(v) for t, v in groups.items() if v}
    if not groups:
        return []
    sh = {t: max(0.01, float((shares or {}).get(t, 0)) or 1.0) for t in groups}
    out, taken = [], {t: 0 for t in groups}
    while any(groups.values()):
        live = [t for t in groups if groups[t]]
        tot = sum(sh[t] for t in live)
        n = len(out) + 1
        t = max(live, key=lambda t: sh[t] / tot * n - taken[t])
        out.append(groups[t].pop(0))
        taken[t] += 1
    return out


def _med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2 if xs else 0


def cmd_learn(min_scored=10, k_prior=5):
    """The daily study.
    1. Snapshot views/likes/comments of every public Short (videos.list statistics, batches of 50).
    2. Score each Short by its views at 48 h after going public (interpolated between snapshots).
    3. Compare kinds (style), hook on/off, layout, captions, posting hour, search query, source channel.
    4. Change tomorrow: the type mix (shares, never below an exploration floor), the order of search queries, and
       'more from this creator' searches for breakout Shorts (3x the channel median). Everything it changed is written
       as plain sentences in data/learn.json "notes" (shown on the dashboard)."""
    import post
    L = load_json(p("data", "learn.json"), {})
    led = load_json(post.LEDGER, [])
    now = dt.datetime.now().astimezone()
    hist = load_json(p("data", "stats_history.json"), {})
    live = [e for e in led if e.get("video_id") and dt.datetime.fromisoformat(e["slot"]) <= now]
    if live and os.path.exists(post.TOKEN):
        yt = post._yt()
        for i in range(0, len(live), 50):
            res = yt.videos().list(part="statistics", id=",".join(e["video_id"] for e in live[i:i + 50])).execute()
            for v in res.get("items", []):
                st = v.get("statistics", {})
                hist.setdefault(v["id"], []).append({"t": now.isoformat(timespec="minutes"), "views": int(st.get("viewCount", 0)),
                                                     "likes": int(st.get("likeCount", 0)), "comments": int(st.get("commentCount", 0))})
        save_json(p("data", "stats_history.json"), hist)
    rows = []
    for e in live:
        slot = dt.datetime.fromisoformat(e["slot"])
        snaps = sorted(hist.get(e["video_id"], []), key=lambda s: s["t"])
        if not snaps:
            continue
        age_h = (now - slot).total_seconds() / 3600
        v48 = views_at(snaps, slot, 48) if age_h >= 48 else None
        m = load_json(p("data", "manifests", e["name"] + ".json"), {})
        rows.append({"name": e["name"], "video_id": e["video_id"], "title": e.get("title"), "style": m.get("style") or "unknown",
                     "length_arm": m.get("length_arm") or "standard",
                     "hook": bool(m.get("hook")), "layout": m.get("layout"), "captions": bool((m.get("captions") or {}).get("words")),
                     "query": m.get("query"), "source": (m.get("credit") or {}).get("channel"), "seconds": m.get("seconds"),
                     "hour": slot.strftime("%H:%M"), "views_48h": round(v48) if v48 is not None else None,
                     "views_now": snaps[-1]["views"], "likes": snaps[-1]["likes"], "age_h": round(age_h)})
    scored = [r for r in rows if r["views_48h"] is not None]
    allv = [r["views_48h"] for r in scored]
    overall = _med(allv) if allv else 0

    def group(key):
        g = {}
        for r in scored:
            g.setdefault(r[key], []).append(r["views_48h"])
        return [{key: k, "n": len(v), "median_views_48h": round(_med(v)), "mean_views_48h": round(sum(v) / len(v))}
                for k, v in sorted(g.items(), key=lambda kv: -_med(kv[1]))]

    types = kinds()
    by_style = {g["style"]: g for g in group("style")}
    notes = []
    if len(scored) < min_scored:
        shares = {t: round(1 / len(types), 3) for t in types}
        notes.append(f"{len(scored)} of {len(rows)} public Shorts are 48 h old; the mix stays equal until {min_scored} are.")
    else:
        floor = min(0.15, 0.5 / len(types))     # exploration: every kind keeps at least this share
        sc = {t: (by_style.get(t, {}).get("n", 0) * by_style.get(t, {}).get("median_views_48h", overall) + k_prior * overall)
              / (by_style.get(t, {}).get("n", 0) + k_prior) for t in types}
        tot = sum(max(1, v) for v in sc.values())
        shares = {t: round(floor + (1 - floor * len(types)) * max(1, sc[t]) / tot, 3) for t in types}
        old = L.get("shares") or {}
        best = max(types, key=lambda t: shares[t])
        parts = ", ".join(f"{t} {by_style[t]['median_views_48h']:,} (n={by_style[t]['n']})" for t in types if t in by_style)
        notes.append(f"Median views at 48 h by kind: {parts}. Next mix: " +
                     ", ".join(f"{t} {shares[t]:.0%}" for t in types) + f" ({best} gets the most).")
        if old and any(abs(shares[t] - old.get(t, 0)) >= 0.05 for t in types):
            notes.append("Mix changed since last run: " + ", ".join(f"{t} {old.get(t, 0):.0%} -> {shares[t]:.0%}" for t in types) + ".")
    # queries
    qg = {}
    for r in scored:
        if r["query"]:
            qg.setdefault(r["query"], []).append(r["views_48h"])
    query_scores = {q: round(_med(v)) for q, v in qg.items() if len(v) >= 2}
    # breakouts -> more from that creator (only for found sources; your own footage has no creator to search)
    extra = L.get("extra_queries") or {}
    word = FC.get("learn_word", "")
    breakouts = []
    if len(scored) >= 5 and overall > 0:
        for r in sorted(scored, key=lambda r: -r["views_48h"]):
            if r["views_48h"] >= 3 * overall:
                breakouts.append({k: r[k] for k in ("name", "video_id", "title", "style", "source", "views_48h")})
                if not r["source"]:
                    continue
                q = f"{r['source']} {word}".strip()
                lst = extra.setdefault(r["style"], [])
                if r["style"] in (FC.get("types") or {}) and q not in lst and q not in FC["types"][r["style"]]:
                    lst.append(q)
                    del lst[:-4]
                    notes.append(f"Breakout: {r['name']} ({r['source']}) got {r['views_48h']:,} views in 48 h, "
                                 f"{r['views_48h'] / overall:.1f}x the median; added a search for more from {r['source']}.")
    arms = list(((MC.get("length_test") or {}).get("arms") or {}))
    length_shares = {a: round(1 / len(arms), 3) for a in arms} if arms else {}
    lg = {g["length_arm"]: g for g in group("length_arm")}
    if arms and all(lg.get(a, {}).get("n", 0) >= 5 for a in arms):
        sc = {a: max(1, lg[a]["median_views_48h"]) for a in arms}
        floor = 0.25
        length_shares = {a: round(floor + (1 - floor * len(arms)) * sc[a] / sum(sc.values()), 3) for a in arms}
        notes.append("Length test: " + " vs ".join(f"{a} {lg[a]['median_views_48h']:,} (n={lg[a]['n']})" for a in arms)
                     + " median at 48 h; next mix " + ", ".join(f"{a} {length_shares[a]:.0%}" for a in arms) + ".")
    for key, label in (("hook", "hook line"), ("captions", "captions"), ("layout", "layout")):
        g = group(key)
        if len(g) == 2 and min(x["n"] for x in g) >= 3:
            notes.append(f"{label}: " + " vs ".join(f"{x[key]} {x['median_views_48h']:,} (n={x['n']})" for x in g) + " median at 48 h.")
    # what the finder saw this week (other people's videos, most viewed first)
    seen = load_json(SEEN, {})
    wk = (now - dt.timedelta(days=7)).replace(tzinfo=None).isoformat()
    trending = {}
    for r in seen.values():
        if (r.get("checked") or "") >= wk and r.get("views") and r.get("type") in types:
            trending.setdefault(r["type"], []).append(r)
    trending = {t: [{"title": r["title"], "channel": r.get("channel"), "views": r["views"], "url": r["url"]}
                    for r in sorted(v, key=lambda r: -r["views"])[:5]] for t, v in trending.items()}
    out = {"updated": now.isoformat(timespec="minutes"), "n_live": len(rows), "n_scored": len(scored),
           "median_views_48h": round(overall), "shares": shares, "length_shares": length_shares,
           "by_length": group("length_arm"),
           "by_style": [dict(by_style.get(t, {"style": t, "n": 0, "median_views_48h": None, "mean_views_48h": None}), share_next=shares[t]) for t in types],
           "by_hook": group("hook"), "by_captions": group("captions"), "by_layout": group("layout"), "by_hour": group("hour"),
           "top": sorted(scored, key=lambda r: -r["views_48h"])[:5], "breakouts": breakouts[:5],
           "query_scores": query_scores, "extra_queries": extra, "trending_sources": trending, "notes": notes,
           "_how": "clipper.cmd_learn: views 48 h after a Short goes public; shares = shrunk medians with a floor so every kind keeps being tested."}
    save_json(p("data", "learn.json"), out)
    log(f"{LABEL} learn: {len(scored)}/{len(rows)} scored; " + (notes[0] if notes else ""))
    return out


def claim_check(min_blocked=1):
    """Look at every upload that is not public yet; if YouTube blocks it in any country (Content ID), take it off
    the schedule (private, no publish time; NOTHING is deleted) and remember the source channel so the finder skips
    it from then on. A video id already in blocked.json is not sent to YouTube again."""
    import post
    common.recover_json(post.LEDGER)
    blocked_path = p("data", "blocked.json")
    common.recover_json(blocked_path)
    led = load_json(post.LEDGER, [])
    blocked = load_json(blocked_path, [])
    already = {e.get("video_id") for e in blocked if e.get("video_id")}
    if any(e.get("video_id") in already for e in led):
        led = [e for e in led if e.get("video_id") not in already]
        save_json(post.LEDGER, led)
    now = dt.datetime.now().astimezone()
    up = [e for e in led if e.get("video_id") and not e.get("blocked")
          and dt.datetime.fromisoformat(e["slot"]) > now]
    if not up:
        return 0
    yt = post._yt()
    claimed = load_json(p("data", "claimed_channels.json"), {})
    n = 0
    for i in range(0, len(up), 50):
        chunk = up[i:i + 50]
        res = yt.videos().list(part="status,contentDetails", id=",".join(e["video_id"] for e in chunk)).execute()
        by = {v["id"]: v for v in res.get("items", [])}
        for e in chunk:
            v = by.get(e["video_id"])
            if not v:
                continue
            rr = v["contentDetails"].get("regionRestriction") or {}
            nb = len(rr.get("blocked", []))
            if nb < min_blocked and "allowed" not in rr:
                continue
            st = v["status"]
            yt.videos().update(part="status", body={"id": e["video_id"], "status": {
                "privacyStatus": "private", "publishAt": None, "selfDeclaredMadeForKids": False,
                "embeddable": st.get("embeddable", True), "license": st.get("license", "youtube"),
                "publicStatsViewable": st.get("publicStatsViewable", True)}}).execute()
            m = load_json(p("data", "manifests", e["name"] + ".json"), {})
            ch = (m.get("credit") or {}).get("channel")
            e["blocked"] = f"Content ID: blocked in {nb} countries; taken off the schedule {now:%m/%d %H:%M}, kept private"
            if ch:
                claimed[ch] = {"video": e["video_id"], "short": e["name"], "when": now.isoformat(timespec="minutes")}
            log(f"{LABEL} claims: {e['name']} https://youtu.be/{e['video_id']} blocked in {nb} countries "
                f"({ch or 'own footage'}); unscheduled and kept private, nothing deleted")
            n += 1
    if n:   # one blocked.json row per video id; the ledger drop is last so a crash cannot duplicate the row
        fresh = load_json(blocked_path, [])
        have = {e.get("video_id") for e in fresh if e.get("video_id")}
        for e in led:
            if e.get("blocked") and e.get("video_id") not in have:
                fresh.append(e)
                have.add(e["video_id"])
        save_json(blocked_path, fresh)
        save_json(p("data", "claimed_channels.json"), claimed)
        save_json(post.LEDGER, [e for e in led if not e.get("blocked")])
    return n


def prune_sources(keep_hours=72):
    """Delete DOWNLOADED sources that were cut more than keep_hours ago (the manifest keeps the source URL).
    Your own footage in inbox/ is never touched."""
    seen = load_json(SEEN, {})
    now = dt.datetime.now()
    n = 0
    for r in seen.values():
        if r.get("own"):
            continue
        f = os.path.join(HERE, r.get("file") or "")
        if r.get("status") == "used" and r.get("file") and os.path.isfile(f):
            if (now - dt.datetime.fromtimestamp(os.path.getmtime(f))).total_seconds() > keep_hours * 3600:
                os.remove(f)
                r["file_removed"] = now.isoformat(timespec="seconds")
                n += 1
    save_json(SEEN, seen)
    if n:
        log(f"{LABEL} prune: removed {n} used downloaded source files")


def cmd_remake(name):
    """Re-render one Short from its manifest: same source and cut, current captions/render settings."""
    mp = p("data", "manifests", name + ".json")
    m = load_json(mp, None)
    if not m:
        print("no manifest", name)
        return 1
    src = os.path.join(HERE, m["source_path"])
    out = p("ready", name + ".mp4")
    tmp = out + ".new.mp4"
    words, cap_note = transcribe(src, m["start_s"], m["end_s"])
    cr = m.get("credit") or {}
    t = m.get("tests") or {}
    m["hook"] = (hook_text(source_title(m.get("source", ""), cr.get("channel") or ""))
                 if (MC.get("hook") or {}).get("enabled") and t.get("hook") != "off" else None)
    m["layout"] = render(src, m["start_s"], m["end_s"], tmp, words, m["hook"], t.get("layout") or m.get("frame") or "blur",
                         m.get("cam"))
    probs = verify(tmp)
    if probs:
        os.remove(tmp)
        print(name, "failed:", "; ".join(probs))
        return 1
    os.replace(tmp, out)
    m["captions"] = {"words": len(words), "note": cap_note, "text": " ".join(x[2] for x in words)[:600]}
    m["remade"] = dt.datetime.now().isoformat(timespec="seconds")
    save_json(mp, m)
    log(f"{LABEL} remake: {name} captions: {cap_note}")
    return 0


def main(argv):
    for d in ("data", "ready", "logs", "inbox"):
        os.makedirs(p(d), exist_ok=True)
    cmd = argv[0] if argv else "status"
    arg = argv[1] if len(argv) > 1 else None
    if cmd == "ingest":
        print(cmd_ingest(), "new videos from inbox/")
    elif cmd == "find":
        print(cmd_find(int(arg) if arg else None), "downloaded")
    elif cmd == "make":
        print(cmd_make(int(arg) if arg else 10), "made")
    elif cmd == "remake":
        names = [arg] if arg else sorted(f[:-5] for f in os.listdir(p("data", "manifests")) if f.endswith(".json"))
        for n in names:
            if os.path.exists(p("ready", n + ".mp4")):
                cmd_remake(n)
    elif cmd == "learn":
        o = cmd_learn()
        print(json.dumps({k: o[k] for k in ("n_live", "n_scored", "shares", "notes")}, indent=1))
    elif cmd == "daily":
        try:
            cmd_learn()             # study first, so today's find/make use the new mix
        except Exception as ex:
            log(f"{LABEL} learn: failed: {ex!r}"[:300])
        cmd_ingest()
        cmd_find()
        cmd_make(MC.get("per_run", 10))
        prune_sources()
        import post
        try:
            claim_check()           # before posting: unschedule anything YouTube blocked since the last run
        except Exception as ex:
            log(f"{LABEL} claims: check failed: {ex!r}"[:300])
        post.cmd_run()
    elif cmd == "claims":
        print(claim_check(), "unscheduled")
    else:
        cmd_status()
