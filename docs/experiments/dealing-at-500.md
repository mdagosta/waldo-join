# Dealing slices at 500: the relay's levers 2 and 4

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

docs/experiments/many-slices.md's levers 2 (merge replicas first) and 4 (rotate slices across rounds), read
against how join runs a round (join-diloco, 2026-12-13). A plan: no code until the slices pools'
curve is in. Four things join already does change what the levers mean.

## What join does

1. **Join's replicas are verification, not averaging.** `replicas: 2` puts two identities on the same
   unit: the same sources, seed and budget, so the same work. A closer scores them and accepts the
   one most others agree with (MODEL-JOIN, "Judging and closing"); it doesn't average them, and
   averaging would add nothing. Several contributors doing *different* work on one slice are
   several units on the same sources.
2. **A two-level plain mean is the flat mean.** The token-weighted mean is linear: the mean of each
   slice's mean, weighted by the slice's tokens, is the mean of all units. So lever 2's point,
   that dilution comes from how many distinct slices there are and not how many people, holds for
   join's flat mean already: units on one slice agree and lower the noise in the same mean. A
   two-level merge changes only two things: **weighting** (flat, a slice with ten units weighs ten
   times one with a single unit; two-level can weigh slices equally) and **work** (below).
3. **Units on the same sources overlap in records.** A pretraining unit shuffles its sources'
   records by its seed (`canonicalRecordSource`); the rung's template sets a buffer of a million
   records and 4 GiB, so a whole slice (35-63M tokens) is shuffled at once, and a unit's 11M tokens
   are a random quarter of it. Two units on one slice, by different seeds, share about a quarter of
   their records (one unit's successive rounds too), and each holds out records the other trains on.
   Fine-tuning units get `filter.slice: {index, count}`, a hash split into disjoint shares
   (`corpus.SliceFilter`); pretraining units don't, though the filter works on any corpus.
4. **Rotation has nothing to rotate within a segment.** Every unit starts every round from the
   round's merge, so no model stays with a group, and which identity trains which slice doesn't shape
   the weights. Lever 4 came from waldito's skill split, where each contributor's model stayed on one
   skill; join's rounds don't keep one. What can rotate is **coverage**: which slices a segment's
   units hold, when the corpus has more slices than a round has units. A segment's run file can't
   change once its rounds begin, so that's the relay dealing the next segment, and momentum across
   segments (join-diloco 1600b20) lets the outer step carry through the change.

## What it means at 500

- **Units are slices times shares.** The relay deals slices by lever 1's rules (mixed, not skewed),
  then splits a slice with more contributors than one unit into k units on the same sources, each
  `filter.slice: {index: i, count: k}`: disjoint records, disjoint held-out sets. The join change is
  small: a unit's data names its share beside its sources (`units: {go-1a: {sources: [...], share:
  [0, 2]}}`, or the like), and `unitCompose` sets the filter for pretraining as it does for
  fine-tuning.
- **Coverage runs the other way.** At 500 contributors and `replicas: 2`, a round is 250 units, and at
  this rung's 11M tokens a unit that's 2.8B tokens a round. The permissive corpus's four languages
  hold 0.64B. So at 500 the risk isn't a slice left out, it's every slice repeated within a round:
  the model and corpus grow with the contributors (the parked stack-v2-edu split), or units get
  fewer tokens, which serial steps forbid (many-slices, "Serial steps matter").
- **Closing is the real case for two levels.** A closer fetches every accepted unit's model, scores
  every replica and the merge on every unit's held-out records, and merges them all: linear in
  units. Six units close in 15-45 minutes; 250 would take most of a day on one closer. Two-level
  closing (each group's closers merge its slice, then the round's closers merge the groups'
  merges) spreads that work, and by item 2 gives the same mean. That's a join change, larger than
  the rest, and only worth it once closing time is measured against units.

## What to measure first

- **The pools, as planned**: the mixed pool's 12 are six slices twice (mix-N and mix-Nb, same
  repos, another seed), the language pool's 12 are twelve slices. Their 12-unit merges, side by
  side, say whether more units on the same slices help less than more slices (item 2) or as much.
- **Closing time against units**: from the closers' logs on code-4/code-5 (six units) and the slices
  pools' merges (4, 8, 12 at once, with `make slices-merge`'s times), minutes per unit merged and
  scored.

## What the pools say (the Mac, 2026-12-15; docs/experiments/slices-results.md)

- **Deal mixed slices.** Lever 1 holds. Balanced language-heavy units merge to 3.210 at 12, which is
  above the base (3.185) and 0.08 behind the mixed 12 (3.130), worse in every language. A language unit
  alone is far worse off its own language (3.53 alone, against 3.30 for a mixed unit), and the mean
  doesn't bring all of that back.
- **More units in a round give less and less.** The mixed mean gains 0.018 from 4 to 8 units, and
  0.005 from 8 to 12, where the four added units only repeat slices. A plain mean doesn't take a
  longer step with more units, only a cleaner one. So 250 units in a round won't move the model
  forty times as far as six. Beyond what the corpus covers, more contributors need a larger model and
  corpus to make use of them (as in "Coverage runs the other way").
- **The outer step gains as the mean gets cleaner.** Against the plain mean, one round of DiLoCo's step
  at 1.33:

  | pool | 4 units | 8 units | 12 units |
  |---|---:|---:|---:|
  | mixed | -0.010 | +0.004 | +0.009 |
  | language | -0.069 | -0.043 | -0.036 |

  (positive means the outer step did better.) With many agreeing units, scaling the mean delta pays.
  With skewed units, it scales their disagreement too. That's one more reason to deal mixed slices.
- **Closing is scoring, not merging.** Merging takes about 1.5 seconds a unit. Scoring takes 2-6
  minutes a unit: each unit's replicas, then the merge on each unit's held-out records, at 1.5-2
  minutes a pass, with three closers sharing one GPU. At 250 units that's 8-25 hours a closer.
  Two-level merging alone saves only seconds. It helps only by splitting the scoring among closers.

So, at the sizes in view:
- **Shares for pretraining units: not yet.** Until the relay deals more units than slices, a slice
  has one unit. The join change stays small and waits for that.
- **Weighting: by tokens, as now.** Every unit here had the same tokens, and nothing argues for
  weighting by slice.
- **Two-level closing: not yet either.** Scoring first. One pass is 256 records (at most 4 MiB,
  `evaluation_max_records`) through a 20M model, which ought to take seconds. If most of the 1.5-2
  minutes is per-pass overhead, a closer could score all its passes in one waldo process. That's a
  waldo change, and cheaper than a second level of closers.

## Steps

- [x] This plan (2026-12-13).
- [x] The Mac: closing minutes per unit, from what's run (2026-12-15): 2-6 min a unit, nearly all
  scoring.
- [x] The pools' curve in: deal mixed; no shares, no second level yet; weight by tokens (2026-12-15).
- [x] Where a pass's minutes go, from the code (2026-12-15). join scores in a fresh `waldo model train
  --evaluate-only` per pass: per unit, the base, each replica, then the merge. Each pass fetches
  every shard its unit's sources live in, re-hashing any already cached. Then it deletes what it
  fetched, unless `lookaside.cache.retain-completed` is set, and waldo-join didn't set it. code/permissive
  is five shards of about 270 MB (1.15 GB), and a mixed unit's repos span them. So a closer likely
  downloaded up to 1.15 GB for every pass. The three identities likely share the default cache, so
  they also deleted shards from under each other. waldo-join now sets it for each identity, with
  `lookaside.cache` at `~/.waldo/lookaside`: one cache they share (fetches are atomic), kept where
  macOS doesn't clear it as it does `$TMPDIR` (docs/ladder.md had this for rung 0's data), under
  the default 20 GiB bound. The baseline's home (the yardstick, `make slices`) wants the same, and
  then it shares that cache: `WALDO_CONFIG=~/.waldo/baseline/waldo-config.json $WALDO config set
  lookaside.cache.retain-completed true`, and `... config set lookaside.cache ~/.waldo/lookaside`.
  But `~` was each identity's own HOME, so the Mac found three caches, ~1.4 GB each (2026-12-15).
  waldo-join now takes the account's home from the system, not `$HOME` (23a94ba).
- [x] The Mac: one pass timed alone on the GPU (2026-12-15; docs/experiments/slices-results.md, "A scoring
  pass, timed"). About 0.31 s a record and 14 s fixed; the cache saves about 29 s of 122. Records
  are most of a pass, so one process for many passes would save little: that lever is out. 64
  records cut a pass to a third, but they score other records (3.112 against 2.954).
- Open, in plans.md: The Mac: score known models at 64 records, and check their gaps against the 256-record ones:
  code-5's and diloco-1's round merges, whose 256-record losses are in docs/experiments/outer-step-experiment.md.
  If the order and the gaps hold, to within the 0.01 seed noise, closers can score 64 records, and a
  unit closes in about a third of the time.
