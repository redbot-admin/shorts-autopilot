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
- **Hook, captions and layout are observed, not assigned.** The study reports them, but they follow from the
  source (a horizontal video gets the blur layout), so a difference there can come from the source, not the
  setting. Only the kind mix and the length test are true A/B tests here.

## Analyst (optional)

The dashboard's Analyst section renders `web/site/analyst.json` when an `analyst.py` module sits next to
`stats.py`; `stats.build()` calls `analyst.run_all()` at the marked hook point. The expected shape is documented
at the top of `web/site/app.js`.
