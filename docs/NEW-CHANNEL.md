# Adding a channel

One channel is one folder under `channels/`. Everything it needs (config, logins, data, files) lives there.

## Before you start (the owner decides these; nothing gets guessed)

1. **The channel.** It already exists on YouTube, and the owner can sign in to it.
2. **Where the videos come from.** Default: the owner's own footage in `inbox/`. The finder (other people's
   videos) stays off unless the owner has read [YOUTUBE-RULES.md](YOUTUBE-RULES.md) and asks for it.
3. **Titles.** From each video's `.txt` or file name (`title_rule: "source"`), or a list the owner writes
   (`post.titles`). The pipeline never makes up a title.
4. **How often and when.** `post.per_day` and `post.times` (local time, 24 h). Start low; 2 a day is fine.
5. **Description and tags.** Owner's words, or empty.

## Steps

```sh
cp -r channels/example channels/<key>          # key: short, lowercase, no spaces
```

In `channels/<key>/config.json`:

| Setting | Set it to |
|---|---|
| `channel_name` | the channel's name (used in log lines and login prompts) |
| `inbox.enabled` | `true` for own footage |
| `find.enabled` | `false` unless the owner decided otherwise |
| `make.prefix` | 2 to 4 capital letters; every Short's file name starts with it |
| `make.captions.enabled` | `true` only if whisper.cpp and its model are installed and people talk in the videos |
| `make.hook.enabled` | `true` to show the title as a line at the top |
| `make.length_test` | leave on: it finds the better length for this channel |
| `post.per_day`, `post.times` | the owner's schedule |
| `post.title_rule`, `post.titles` | the owner's title choice |
| `post.description`, `post.tags`, `post.category_id` | owner's choice (`22` is People & Blogs) |
| `post.horizon_hours` | `120` (5 days ahead) is the default |

Add the channel to `channels.json` (`key`, `name`, optional `color`).

Then, with the owner at the keyboard for the sign-ins:

```sh
.venv/bin/python run.py <key> login            # owner picks the channel; put the printed id in post.channel_id
.venv/bin/python stats.py login <key>          # optional, read-only analytics for the dashboard
```

Owner: phone-verify the channel in YouTube (thumbnails and upload limit, see [LESSONS.md](LESSONS.md)).

First run by hand:

```sh
.venv/bin/python run.py <key> ingest
.venv/bin/python run.py <key> make 3
.venv/bin/python run.py <key> plan
```

Watch the files in `channels/<key>/ready/` with sound on. When they're right, set `post.enabled` to `true`, run
`.venv/bin/python run.py <key> post`, and schedule it (`sh scripts/install_launchd.sh <key>` or cron).

## The first two weeks

- Day 1 to 2: check the log after each scheduled run.
- Day 3 on: the dashboard shows views at 48 h per Short.
- Once about 10 Shorts are 48 hours old, the daily study starts shifting the mix. Read its notes; don't change
  several settings at once, or you won't know which one mattered.
