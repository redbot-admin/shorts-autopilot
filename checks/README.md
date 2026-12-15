# Verify with math

`python -m checks` measures this pipeline. A program prints a number and `PASS`, `FAIL`, or `KNOWN`. `KNOWN` is a real gap in the current code: the check stays in the suite, CI stays green, and the gap is described on that line. A planted-bug test runs each checker against a broken copy and requires `FAIL`.

Thresholds come from the code and the docs already in the repo (`analyst.FLOOR`, `N_LEAN`, `N_WIN`, `P_WIN`, `make.max_s`, `make.min_mean_volume_db`, `cmd_learn`'s 10 scored Shorts and `min(0.15, 0.5/n)` floor, `post._upload`'s `tries < 5`, `cmd_login`'s `range` bound, the dashboard cookie's 90 days). Nothing new was invented.

## Critical flows

| Flow | State | Why order matters |
|---|---|---|
| Ingest | `data/downloads.json`, files in `inbox/` | A re-run must not ingest twice. Inbox bytes stay put. `prune_sources` may delete an old download and must not touch `inbox/`. |
| Make | `ready/`, `data/manifests/` | `next_name` picks the next file name from what is already on disk. `verify` drops a Short with the wrong size, a length outside 5–60 s, no audio, or mean volume under `min_mean_volume_db`. |
| Post | `ready/` → `review/` or `posted/`, `data/posted.json` | Sound is checked again, then YouTube insert, then the file moves, then the ledger row is saved. Slots already in the ledger are not planned again. Quota and the upload limit stop the run. |
| Claims | ledger → `data/blocked.json`, YouTube privacy | A future upload blocked by Content ID is set private with no `publishAt`, removed from the ledger (the slot can be reused), and recorded. A Short whose slot is already past stays. Nothing on YouTube is deleted. |
| Prune posted | local mp4 under `posted/` | After `keep_posted_video_hours` (48 in the example config) the local file can go. The ledger row, a younger file, `inbox/`, and YouTube stay. |
| Learn / analyst | `data/learn.json`, `data/levers.json` | Under 10 scored Shorts the kind mix stays even. After that every kind keeps the floor in `cmd_learn`. `analyst.judge` keeps `FLOOR` once an arm has `N_LEAN` scores, and says "winner" only at `N_WIN` and `P_WIN`. |
| Login | `secrets/yt_channel.json`, token file | Up to the `range` bound in `cmd_login`. A channel id that does not match `post.channel_id` is not saved. |
| Dashboard gate | signed cookie | Missing Cloudflare secrets answer 503. A wrong password does not set the cookie. A good one does, for 90 days. Logout clears it. A tampered cookie is logged out. |

`python -m checks` explores post/claim/prune sequences, the 70 interleavings of two post jobs, login wrong/right sequences, thumbnail status × HTTP result × file, and Hypothesis examples for `judge`, `views_at`, `pick_moment`, `weighted_interleave`, and titles.

## Measurable

Sound and shape, ingest skip and re-run, inbox bytes, atomic JSON replace, private uploads with `publishAt`, unique slots on one job, quota stop, upload retry bound, claims privacy and "no delete", local prune, learn floor, arm replay, dashboard cookie, no YouTube `delete` call in the tree, finder off in `channels/example/config.json`, secrets not tracked.

## Measured gaps (KNOWN)

These are reproduced by `python -m checks` against the current code. They are not fixed here.

- Ingest marks a silent audio track as downloaded (`clipper.py` `cmd_ingest`). A missing audio stream is skipped. `verify` and `sound_problem` still refuse the silent track before upload.
- A crash after YouTube accepts an upload and before `posted.json` is saved inserts a second video on the next post (`post.py` `cmd_run`).
- A crash after the file moves into `posted/` and before that save leaves the video id unrecorded, and the next post gives the slot to a different Short.
- A crash after `blocked.json` is saved and before the ledger rewrite appends a second blocked record and unschedules the video again (`clipper.py` `claim_check`). Nothing on YouTube is deleted.
- 36 of 70 interleavings of two post jobs fill one slot twice. One job at a time does not.
- Two `make` calls that both call `next_name` before either writes a file pick the same output name.

## Left to a person

Whether a Short is worth posting, the titles and descriptions the owner writes, phone verification, the YouTube password, and whether a Content ID block is real (the check only sees the API flags it is given). `docs/HOW-IT-LEARNS.md` already says small samples lie; the floor is checked, the judgment is not. One daily process is the way the launchd/cron docs run the job; overlapping posts are measured and reported, not papered over.
