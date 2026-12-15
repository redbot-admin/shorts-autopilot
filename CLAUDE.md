# Instructions for a coding agent working in this repo

This repo runs YouTube Shorts channels: cut videos into Shorts, post them on a schedule, learn from their views,
show it on a dashboard. Read README.md first, then the file you're changing. Every module is short on purpose.

## Map

- `run.py <key> <cmd>`: the only entry point for channel work. It sets `CHANNEL_HOME=channels/<key>`.
- `clipper.py`: ingest (inbox), find (optional, yt-dlp), make (ffmpeg render), learn (daily study), claims.
- `post.py`: login, plan, upload with publishAt, thumbnails, sound check before upload.
- `stats.py`: dashboard data for all channels, analytics login, deploy. Analyst hook point inside `build()`.
- `common.py`: paths (`p()` is inside the current channel), JSON, log, ffmpeg/ffprobe/yt-dlp, sound checks.
- `channels/example/config.json`: every setting with a `_note`. Copy it for a new channel.
- `web/site`: static dashboard. `web/functions/_middleware.js`: password gate (Cloudflare secrets).
- `docs/`: SETUP, NEW-CHANNEL, YOUTUBE-RULES, LESSONS, HOW-IT-LEARNS.

## Setting up a new channel from a one-line description

When the owner says something like "a channel of my skateboarding clips, 2 a day":

1. Ask only what you can't know, one question at a time: which YouTube channel (they will sign in), where the
   videos come from (default: their own footage in `inbox/`), the titles (their `.txt` files, file names, or a
   list they write), posting times. Never invent titles, descriptions, tags or facts.
2. Follow docs/NEW-CHANNEL.md: copy `channels/example` to `channels/<key>`, fill the config, add the channel to
   `channels.json`.
3. Hand the owner the commands that need them: `python run.py <key> login`, `python stats.py login <key>`, phone
   verification in YouTube. They type passwords and codes themselves.
4. Run `python -m pytest -q tests/`, then `run.py <key> ingest`, `make 3`, `plan`. Ask the owner to watch the
   files in `ready/` with sound before `post.enabled` goes to true.
5. Schedule it (`scripts/install_launchd.sh <key>` or `scripts/cron.example`) only after the owner says so.

## Safety rules (do not relax these)

- Never commit or print secrets: `secrets/`, `*.pkl`, `client_secret*.json`, tokens, the dashboard password.
  The password lives only in Cloudflare secrets.
- Never delete anything on YouTube, and never delete-and-re-post a Short. There is no delete call; don't add one.
- Never upload a file without sound. Keep both checks (`clipper.verify`, `post.sound_problem`).
- Keep the finder off unless the owner asks for it after reading docs/YOUTUBE-RULES.md. Don't add ways around
  Content ID, region blocks, rate limits or CAPTCHAs.
- No fake views, likes, comments or subscribers, and nothing that automates engagement.
- The owner does every sign-in, phone verification, password and account creation.
- Anything in docs or on the dashboard stated as a fact needs a source next to it. If you don't have one, leave
  it out or ask.
- Change one thing at a time on a live channel, and say what you expect it to change, so the daily study can tell.

## Working conventions

- Run `python -m pytest -q tests/` and `python -m compileall -q .` before every commit.
- Plain sentences in log lines: what happened and what happens next.
- Config over code: a new behaviour gets a config key with a `_note`, off by default if it changes what posts.

## Standing rules

Andrew's standing rules live in the private repo redbot-admin/andrew-brain. Read it before working. Run the verify-with-math checks (`python -m checks`) on every review and every test run, and add an invariant + planted-bug test for any new critical flow.
