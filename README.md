# shorts-autopilot

A small, readable pipeline that turns videos into YouTube Shorts, posts them on a schedule, studies how each one
did, and shifts what it makes next toward what worked. It comes with a private, password-protected dashboard.

It is plain Python and ffmpeg, one folder per channel, no database. Every file is short enough to read in one
sitting, and a coding agent (Claude Code, Codex) can set up a new channel from a one-line description using
[CLAUDE.md](CLAUDE.md).

## Read this first

**Use your own footage.** The default source is an `inbox/` folder per channel: drop your own videos in, and the
pipeline cuts, posts and learns from them. That is the path YouTube rewards, and it keeps you inside the rules.

The optional finder (`find.enabled`, off by default) searches YouTube and downloads other people's videos with
yt-dlp. Before you turn it on, know what that means:

- **YouTube's Terms of Service** say you are not allowed to "access, reproduce, download, distribute ... any
  Content except: (a) as expressly authorized by the Service; or (b) with prior written permission from YouTube
  and, if applicable, the respective rights holders". (youtube.com/static?template=terms, checked 2026-11-19)
- **Content ID** will claim and block clips from creators who use it. YouTube blocks Shorts over one minute that
  contain claimed content (support.google.com/youtube/answer/12504220), so every Short here stays under 58 s.
- **Less reach since 2026-10-01.** TeamYouTube: "Channels identified as primarily aggregating or re-uploading
  other creators' videos without significant changes will likely see less distribution within the Shorts feed."
  (support.google.com/youtube/thread/470890423)
- **The edits this pipeline makes are not "original" by YouTube's definition.** The same post says: "Rather than
  making minor technical edits or template-based changes simply to alter a video, focus on bringing your own
  voice, storytelling, or distinct point of view." Reframing, captions, a hook line and loudness are template
  edits. They help a Short look right; they don't make someone else's clip yours.
- **Reused content can keep a channel out of the Partner Program**, even with the original creator's permission
  (support.google.com/youtube/answer/1311392).

More, with sources: [docs/YOUTUBE-RULES.md](docs/YOUTUBE-RULES.md).

## What it does every day

| Step | Command | What happens |
|---|---|---|
| Learn | `run.py <key> learn` | Snapshots views of every public Short, scores each at 48 h, compares kinds, lengths, hook, captions, layout and posting hour, and shifts tomorrow's mix toward what did better (every kind keeps a floor share so it keeps being tested). |
| Ingest | `run.py <key> ingest` | New videos in `channels/<key>/inbox/` become sources. Silent files are skipped. Nothing in `inbox/` is ever moved or deleted. |
| Find (optional) | `run.py <key> find` | Off by default. YouTube searches through yt-dlp; see the warnings above. |
| Make | `run.py <key> make` | Cuts the loudest sustained moment into a 1080x1920 Short under 58 s, normalises loudness, optional captions (whisper.cpp) and hook line, picks a cover frame. A Short with no sound, or silent sound, is never kept. |
| Claims | `run.py <key> claims` | Any scheduled upload YouTube blocks (Content ID) is taken off the schedule and kept private. Nothing is deleted. |
| Post | `run.py <key> post` | Re-checks the sound of each file, uploads it private with a publish time, sets the cover as the thumbnail. Schedules up to `horizon_hours` ahead (default 120 h, 5 days). |
| Dashboard | `stats.py daily` | Builds the dashboard data for every channel and (optionally) deploys it to Cloudflare Pages behind a password. |

`run.py <key> daily` does learn, ingest, find, make, prune, claims and post in that order. Schedule it twice a day
with `scripts/install_launchd.sh` (Mac) or `scripts/cron.example` (Linux).

## Quick start

```sh
git clone <this repo> && cd shorts-autopilot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests/          # offline checks, no YouTube needed

cp -r channels/example channels/mychannel     # then edit channels/mychannel/config.json
cp channels.example.json channels.json        # list your channels for the dashboard
# put secrets/client_secret.json in place (docs/SETUP.md, Google Cloud step)
.venv/bin/python run.py mychannel login       # pick your channel in the browser
# drop a few of your own videos into channels/mychannel/inbox/
.venv/bin/python run.py mychannel ingest
.venv/bin/python run.py mychannel make
.venv/bin/python run.py mychannel plan        # what would post, and when; uploads nothing
```

When the plan looks right, set `post.enabled` to `true` in the channel's config and schedule `daily`. The full
walkthrough, from an empty Mac to a deployed dashboard, is [docs/SETUP.md](docs/SETUP.md).

## How it learns

The study scores every Short by its views 48 hours after it went public, then compares groups: kind of source,
length (a built-in 12 s vs 20 s test), hook line, captions, layout and posting hour. It writes plain sentences
about what it changed to `data/learn.json`, and the dashboard shows them. Details and limits (small samples lie):
[docs/HOW-IT-LEARNS.md](docs/HOW-IT-LEARNS.md).

On top of that, **the analyst** (`analyst.py`, run by every `stats.py build`) works like a small analytics team:

- reads every Short's views every few hours and, from YouTube Analytics, how much of it people watched;
- says **why** in plain sentences, each tagged Measured, Pattern or Guess ("few views but watched well: YouTube
  showed it to few people" is a different problem from "people left in the first seconds");
- runs **real A/B tests** (`make.tests`): each new Short gets a random arm, for example the layout of a wide video
  (shrunk over a blurred copy, a 4:5 crop, or a full-screen crop that follows the action) or the hook line on or
  off; once every arm has 6 Shorts at 48 h it moves the mix toward the winner and keeps every arm at 15% or more;
- shows the market (optional niche scan) and a "Needs you" list for changes you want to approve yourself.

Its report is the Analyst card on each channel's dashboard page. How it decides: [docs/HOW-IT-LEARNS.md](docs/HOW-IT-LEARNS.md).

## Files

```
run.py            one entry point: python run.py <channel-key> <command>
clipper.py        ingest, find (optional), make, learn, claims
post.py           login, plan, upload with a schedule, thumbnails, sound check before upload
stats.py          dashboard data for every channel, Analytics login, deploy
analyst.py        the study: why each Short did what it did, A/B tests, the next mix
common.py         paths, JSON, log, tools on PATH, sound checks
channels/example  a channel folder to copy (config.json + inbox/)
web/site          the dashboard (static HTML, JS, CSS)
web/functions     the password gate (Cloudflare Pages Functions)
scripts/          launchd and cron scheduling
docs/             setup, new channel, YouTube rules, lessons, how it learns
tests/            offline tests (ffmpeg needed for the own-footage test)
```

Per channel, created as it runs and never committed: `secrets/` (logins), `data/` (ledger, manifests, history),
`ready/` (made, not posted), `posted/`, `review/` (refused files), `logs/`, `library/` (downloads, finder only).

## Rules the code keeps

- No silent upload: sound is checked when a Short is made and again right before upload.
- Nothing is ever deleted on YouTube, and nothing is deleted and re-posted.
- Your inbox is read-only to the pipeline.
- Titles come from you (an inbox `.txt`, the file name, or your own list in `post.titles`). The pipeline never
  writes a title of its own.
- Secrets stay in `secrets/` folders, which git ignores.

## License

MIT. See [LICENSE](LICENSE).
