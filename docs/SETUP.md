# Setup, from an empty computer to a posting channel and a live dashboard

About an hour the first time. Steps marked **you** need a person (a browser sign-in, a phone, a password); the rest
can be done by a coding agent following [CLAUDE.md](../CLAUDE.md).

## 1. Install the tools

Mac (with Homebrew):

```sh
brew install python ffmpeg node
brew install yt-dlp          # only if you will turn on the optional finder
brew install whisper-cpp     # only if you want burned-in captions
```

Linux (Debian or Ubuntu):

```sh
sudo apt-get install -y python3 python3-venv ffmpeg nodejs npm
```

Captions (optional): whisper.cpp needs a model file. Put it at `~/whisper-models/ggml-large-v3-turbo.bin`, or set
`make.captions.model` in the channel config to wherever you keep it. Models are listed in the whisper.cpp project
(github.com/ggml-org/whisper.cpp). Without whisper.cpp or the model, captions are skipped and everything else
works.

## 2. Python

```sh
cd shorts-autopilot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests/
```

All tests should pass. They use no network and no YouTube.

## 3. A channel folder

```sh
cp -r channels/example channels/mychannel
cp channels.example.json channels.json
```

Edit `channels.json` so its one entry has `"key": "mychannel"` and your channel's name. Then go through
`channels/mychannel/config.json`; every setting has a `_note` next to it. [NEW-CHANNEL.md](NEW-CHANNEL.md) is the
checklist.

## 4. Google Cloud (once, for all your channels) **you**

1. Open console.cloud.google.com and create a project (any name).
2. APIs & Services, Library: enable **YouTube Data API v3** and **YouTube Analytics API**.
3. APIs & Services, OAuth consent screen: user type External; add your own Google account as a test user.
4. APIs & Services, Credentials: Create credentials, OAuth client ID, application type **Desktop app**.
   Download the JSON and save it as `secrets/client_secret.json` in the repo root (git ignores `secrets/`).

Know this about step 3: Google's OAuth documentation says a project with an External consent screen whose
publishing status is "Testing" "is issued a refresh token expiring in 7 days" (developers.google.com/identity/
protocols/oauth2, checked 2026-11-19). In Testing you will have to sign in again every week, and scheduled runs
will fail with a login error until you do. Changing the publishing status to "In production" avoids that.

Quota: every API call spends units from the project's daily quota, and uploads cost the most. All your channels
share one project's quota. Google's price list: developers.google.com/youtube/v3/determine_quota_cost. When the
quota runs out the log says `quotaExceeded` and the rest go on the next run.

## 5. Sign the channel in **you**

```sh
.venv/bin/python run.py mychannel login
```

A browser opens. Pick the Google account that owns the channel, then the channel itself if Google lists several
(brand accounts). The command prints the channel id: put it in `post.channel_id` in the channel's config. From
then on every upload checks that the saved login is still for that channel, and stops if it isn't.

Optional, for the dashboard's daily views chart (read-only):

```sh
.venv/bin/python stats.py login mychannel
```

## 6. Phone-verify the channel **you**

In YouTube, verify the channel with a phone number (youtube.com/verify). Without it, in our runs, YouTube refused
every custom thumbnail with a 403 and stopped uploads after about 10 in a day (`uploadLimitExceeded`). See
[LESSONS.md](LESSONS.md).

## 7. First Shorts, by hand

```sh
# put a few of your own videos into channels/mychannel/inbox/ (optional: a same-name .txt with the title)
.venv/bin/python run.py mychannel ingest
.venv/bin/python run.py mychannel make
open channels/mychannel/ready/        # Mac; watch them, with sound
.venv/bin/python run.py mychannel plan
```

`plan` lists what would upload and when, and anything blocking it. When it looks right, set `post.enabled` to
`true` and run:

```sh
.venv/bin/python run.py mychannel post
```

Each Short goes up private with a publish time; YouTube makes it public at that time by itself.

## 8. Schedule it

Mac:

```sh
sh scripts/install_launchd.sh mychannel    # run.py mychannel daily at 6:15 AM and 4:15 PM
sh scripts/install_launchd.sh stats        # dashboard every 3 hours
```

Linux: copy the lines from `scripts/cron.example` into `crontab -e` and change the path and key.

The computer has to be on and online at those times. Because uploads are scheduled days ahead
(`post.horizon_hours`, default 120), a missed run doesn't leave a gap on the channel.

## 9. The dashboard

Build it and look at it locally:

```sh
.venv/bin/python stats.py build
cd web/site && python3 -m http.server 8765    # then open http://localhost:8765
```

(Locally there is no password page; that part runs on Cloudflare.)

Publish it on Cloudflare Pages behind a password **you** (needs a free Cloudflare account):

```sh
cd web
npx wrangler login
npx wrangler pages project create your-dashboard-project
npx wrangler pages secret put DASH_PASSWORD --project-name your-dashboard-project
npx wrangler pages secret put DASH_SECRET   --project-name your-dashboard-project   # any long random string
```

Put the same project name in `web/wrangler.toml` and in `channels.json` under `dashboard.pages_project`, set
`dashboard.deploy` to `true`, then:

```sh
.venv/bin/python stats.py deploy
```

The password lives only in Cloudflare's secrets, never in this repo.

## 10. Every day after that

- Watch `channels/<key>/logs/autopilot.log`. Every upload, refusal, block and limit is one plain line.
- Files that failed the sound check are in `channels/<key>/review/`.
- Read the dashboard's study notes after a week; nothing meaningful shows before about 10 Shorts are 48 hours old.
