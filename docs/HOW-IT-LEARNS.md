# How it learns

`run.py <key> learn` runs first in every `daily`, so today's Shorts are made with what yesterday taught.

## The daily study (clipper.cmd_learn)

1. **Snapshot.** Views, likes and comments of every public Short (Data API `videos.list`, 50 per call), appended
   to `data/stats_history.json`. The dashboard build adds snapshots too.
2. **Score.** Each Short's views 48 hours after it went public, interpolated between the snapshots on either
   side. A Short younger than 48 h isn't scored yet.
3. **Compare.** Median views at 48 h by kind of source, length arm, hook on or off, captions on or off, layout
   (vertical or horizontal over blur), posting hour, search query and source creator.
4. **Change tomorrow.**
   - The mix of kinds: each kind's share follows its median, shrunk toward the channel median while it has few
     Shorts, and never below a floor (about 15%), so a kind that started badly keeps being tested.
   - The length test: 12 s vs 20 s by default; once both arms have 5 scored Shorts, the better one gets more.
   - The finder (if on): queries whose Shorts did best are searched first; a breakout (3x the channel median)
     adds a "more from this creator" search.
5. **Explain.** Every change is written as a sentence in `data/learn.json` "notes"; the dashboard shows them.

Nothing changes until 10 Shorts are 48 hours old.

## Limits

- **Small samples lie.** One Short can get 100 times another. A difference between two groups of 5 is usually
  noise. Believe a difference when it holds across 10+ Shorts per group and keeps holding.
- **Views alone don't say why.** A Short can get few views because YouTube showed it to few people, or because the
  people who saw it swiped away. YouTube Analytics (`stats.py login <key>`) has average percentage viewed per
  Short, 1 to 2 days late, which separates the two.
- **Captions, posting hour and kind of source are observed, not assigned.** A difference there can come from the
  source, not the setting. The analyst reports them as "Pattern", never as proof. Layout and hook are assigned at
  random when their tests are on (`make.tests`), so those comparisons are fair.

## The analyst (analyst.py)

`stats.py build` runs it for every channel. Schedule the stats job every 3 hours so each Short gets a reading every
3 hours.

**What it reads:** `data/posted.json`, each Short's manifest (how it was made and which test arms it got), views
from the Data API for every public Short up to 10 days old, and from YouTube Analytics (after `python stats.py login
<key>`; 1 to 2 days behind) engaged views, average % viewed, subscribers gained and shares per Short. The API has
no swipe-away rate and no impressions for Shorts, so average % viewed is the closest signal to "did people stay".

**How it reads a Short** (48 hours after it went public, views interpolated between two real readings):

| Views vs the typical Short | Watched vs the typical % | Read |
|---|---|---|
| a third or less | at or above | YouTube showed it to few people: look at the topic, the source, originality |
| a third or less | below | people left early: look at the first seconds |
| 3x or more | at or above | people stayed, so YouTube kept showing it |

That table is a rule of thumb, and the report labels it "Guess". Every line in the report carries one of three
labels: **Measured** (a YouTube number), **Pattern** (a comparison that wasn't randomised, or a small sample),
**Guess**.

**How it changes things.** Tests live in `make.tests` in the channel's config. Each new Short gets one random arm
per test (`clipper.pick_arm`): drawn separately per test so two tests never move in lock-step, weighted by
`data/levers.json`, and seeded by the Short's name so a remake keeps its arm.

| Shorts at 48 h in every arm | What happens |
|---|---|
| fewer than 6 | even split ("collecting") |
| 6 or more | share = 15% + the rest in proportion to how often the arm has the best typical Short in 2,000 resamples |
| one arm best in 95% of resamples, 15+ each | "winner"; the others keep 15% so a change at YouTube still shows up |

Views are compared on a log scale because one Short can get 100 times another.

**Built-in tests:**

- `layout` (wide sources only): `blur` (the whole picture over a blurred copy; it fills about a third of the
  screen), `zoom` (a 4:5 crop, picture about twice as big) and `fill` (a 9:16 crop, full screen). The crops follow
  the action: the column centre of frame-to-frame change, minus the frame's median change so a camera pan doesn't
  count, pulled toward the centre and smoothed.
- `hook`: the title box on or off (only when `make.hook.enabled` is true).
- `length` (the older `make.length_test`, judged by the daily study): 12 s vs 20 s.

**What it will not change by itself:** titles, descriptions and anything else public in words, the look you chose,
new kinds of content. Put those in `analyst.proposals` and they show under "Needs you".

**Why it takes time.** About 6 Shorts per arm, 48 hours old, before anything moves. At 5 Shorts a day with a
three-arm test that is roughly 4 days of new Shorts plus 2 days to score them. The tests find big differences (2x
or more) first; small ones need many more Shorts.

**Files:** `<channel>/data/analyst.json` (the report), `<channel>/data/levers.json` (the next mix),
`<channel>/data/analyst/` (readings), `web/site/analyst.json` (all reports, for the dashboard),
`tests/test_analyst.py`.
