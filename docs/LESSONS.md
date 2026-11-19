# Lessons from running channels on this pipeline

What went wrong in practice, and what the code now does about it. These are operational observations from our own
runs, not YouTube policy; YouTube's rules are in [YOUTUBE-RULES.md](YOUTUBE-RULES.md).

## 1. A batch of Shorts went up with no sound

Nobody noticed until they were scheduled. Fixing it would have meant deleting and re-posting, which YouTube may
treat as spam. Now: `clipper.verify()` refuses a Short with no audio stream or with silent audio when it is made,
and `post.sound_problem()` checks again right before every upload. A refused file moves to `review/` with a log
line saying why. Watch the first Shorts of any new channel with the sound on.

## 2. Unverified channels hit an upload limit

A channel that wasn't phone-verified stopped accepting uploads after about 10 in a day (`uploadLimitExceeded`).
The poster now logs that plainly and stops; the rest go on the next run. Phone-verify every channel before it
starts posting.

## 3. Custom thumbnails need a verified channel

Until the channel was phone-verified, every thumbnail upload came back 403. The poster marks those as
`refused 403` and doesn't retry them. After verifying, clear the `thumb` field of those entries in
`data/posted.json` and run `run.py <key> thumbs`.

## 4. Content ID blocks before the Short goes public

A clip cut from a very big creator's video was blocked in most countries while it was still scheduled. Now:
`claims` (part of `daily`) unschedules any blocked upload and keeps it private, nothing is deleted, and the finder
skips that creator for good. The finder also skips channels above `find.max_channel_followers`.

## 5. Scheduled runs fail when the computer is asleep or offline

Runs failed on network errors (name resolution) for most of a day. Because uploads are scheduled days ahead
(`post.horizon_hours`), the channel kept posting. Check the log after a computer restart or a network change.
On a Mac, keep it plugged in and set it not to sleep during the run times.

## 6. One quota for all channels

All channels share one Google Cloud project's daily API quota. Uploads (`videos.insert`) have their own bucket of
about 100 calls a day per project (developers.google.com/youtube/v3/determine_quota_cost, checked 2026-11-14), so
adding channels means fewer uploads per channel per day before `quotaExceeded`.

## 7. Never delete and re-post

If a Short is wrong, leave it (or set it to private yourself) and fix the next one. The code has no delete call.

## 8. Small samples lie

Shorts views vary enormously from one Short to the next. Wait for about 10 Shorts per group before believing a
difference, change one thing at a time, and judge at 48 hours. YouTube Analytics runs 1 to 2 days behind.

## 9. Template edits don't make a clip yours

Captions, reframing, a hook line and a fixed intro made the Shorts look better; they did not make reused clips
count as original. What does is in [YOUTUBE-RULES.md](YOUTUBE-RULES.md), "What makes a clip count as yours".

## 10. One login per channel, checked every time

Google's account chooser makes it easy to sign in to the wrong channel. Each channel has its own login file, and
every post run checks the login's channel id against `post.channel_id` before uploading anything.
