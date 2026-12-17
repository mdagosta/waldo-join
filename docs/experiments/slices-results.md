# Slices results (the Mac, 2026-12-15)

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

Results from the offline pools in docs/experiments/many-slices.md (ladder `tools/slices.py`, `make slices-*`),
and closing times for dealing-at-500 (ladder docs/experiments/dealing-at-500.md). Mac-owned; waldo-dev reads it
from main.

## The pools' table

Every unit is 341 steps × 32 sequences from code-4's final merge (yardstick 3.185). The merges are
one round. "outer" is the outer step at scale 1.33, with no momentum. Yardstick: code-2 round 0's held-out
records, four languages, mean loss (lower is better). Seed noise is about 0.01.

| pool | size | method | mean | min | max | scored |
|---|---:|---|---:|---:|---:|---:|
| mixed | 1 | unit | 3.301 | 3.274 | 3.326 | 12 of 12 |
| mixed | 4 | mean | 3.153 | 3.146 | 3.165 | 3 of 3 |
| mixed | 4 | outer | 3.163 | 3.152 | 3.180 | 3 of 3 |
| mixed | 8 | mean | 3.135 | 3.130 | 3.138 | 3 of 3 |
| mixed | 8 | outer | 3.131 | 3.124 | 3.135 | 3 of 3 |
| mixed | 12 | mean | 3.130 | 3.130 | 3.130 | 1 of 1 |
| mixed | 12 | outer | 3.121 | 3.121 | 3.121 | 1 of 1 |
| language | 1 | unit | 3.528 | 3.375 | 3.743 | 12 of 12 |
| language | 4 | mean | 3.252 | 3.235 | 3.263 | 3 of 3 |
| language | 4 | outer | 3.321 | 3.301 | 3.336 | 3 of 3 |
| language | 8 | mean | 3.221 | 3.216 | 3.229 | 3 of 3 |
| language | 8 | outer | 3.264 | 3.259 | 3.275 | 3 of 3 |
| language | 12 | mean | 3.210 | 3.210 | 3.210 | 1 of 1 |
| language | 12 | outer | 3.246 | 3.246 | 3.246 | 1 of 1 |

Each language subset holds one unit of each language per four, so every merge is balanced.
The mixed pool's 12 are six slices twice (mix-N and mix-Nb, another seed).

The 12-unit merges, by language:

| merge | go | python | rust | ts | mean |
|---|---:|---:|---:|---:|---:|
| mixed-12 mean | 3.078 | 3.097 | 3.238 | 3.105 | 3.130 |
| mixed-12 outer | 3.067 | 3.089 | 3.232 | 3.096 | 3.121 |
| language-12 mean | 3.159 | 3.183 | 3.307 | 3.192 | 3.210 |
| language-12 outer | 3.198 | 3.221 | 3.344 | 3.222 | 3.246 |

Language units alone are good at their own language and much worse at the rest. For example,
go-1 scores 2.919 on go and 3.87-4.16 on the others; rust-1, all of rust-lang/rust, scores 3.83-4.00
off rust.

## What it says

- **Mixed slices merge well, and more slices help less and less.** The mean goes 3.153 at 4, 3.135 at 8
  and 3.130 at 12, all below the base. Going from 8 to 12 adds repeats of the same six slices, and they add
  0.005.
- **Language-heavy slices merge worse.** Balanced across languages, the 12-unit mean is 3.210: above the
  base (3.185), and 0.08 behind the mixed 12, eight times the seed noise. It is worse in every language,
  so the units' specialisation isn't cancelling out. The units drift twice as far (3.53 alone against 3.30)
  and the mean recovers most of it, but not all.
- **The outer step at 1.33 helps mixed slices a little and hurts language slices.** Mixed: 0.009 better
  at 12. Language: 0.036 worse at 12, and 0.069 worse at 4. Scaling the average delta also scales the
  disagreement. This is one round with no momentum, so it says nothing against diloco-1's multi-round
  win (0.108). It does say a language-heavy round makes DiLoCo's step riskier.
- **For 500, the dealing matters more than the merge.** If each unit gets a mixed share across languages,
  the merge works. Language-heavy units cost about 0.08 a round here. Arm C's lower peak lr (0.0003) may
  shrink the drift; it's worth trying on the language pool before deciding.

## Closing minutes per unit

**The merge itself is seconds.** The models' write times on the Mac (M2 Max, 20M parameters): 4 units in
about 9 s, 8 in 15 s, 12 in 21 s. That's about 1.5 s a unit plus a few seconds fixed, the same for mean
and outer. code-5's closer merged its six in 11 s.

**Closing a round is scoring.** In code-5, each closer scores the units and then the merge on each unit's
held-out records, about 1.5-2 min a pass for each unit. Times run from the first close claim to the
merge that decided the round (the second, the vote), with three closers sharing the one Mac GPU:

| round | fastest closer | decided | per unit (fastest / decided) |
|---|---:|---:|---|
| 0 | 22 min | 25 min | 3.6 / 4.2 |
| 1 | 10 min | 34 min | 1.6 / 5.7 |
| 2 | 17 min | 19 min | 2.8 / 3.1 |
| 3 | 16 min | 25 min | 2.7 / 4.1 |

That's about 2-6 minutes a unit, nearly all of it scoring, against 1.5 seconds of merging. At 250 units
on one closer, that's 8-25 hours, and the merge would be about 6 of those minutes. So the lever is the
scoring: fewer held-out records per unit, closers splitting the scoring, or two-level closing (which
splits it too). Two-level merging alone wouldn't save anything. These times also include the three
closers competing for one GPU, so a closer on its own machine would be faster. That needs measuring.

## A scoring pass, timed (2026-12-15)

One `--evaluate-only` pass of the go probe on code-5's final merge, alone on the GPU, run as
yardstick.py runs it, with the baseline's home on the shared, retained cache (`~/.waldo/lookaside`):

| pass | records | seconds | held-out loss |
|---|---:|---:|---:|
| empty cache | 256 | 122 | 2.954 |
| warm cache | 256 | 93 | 2.954 |
| warm cache | 64 | 34 | 3.112 |

- **Download:** about 29 s for 1.3 GB, six shards. The cache saves that much of each pass, a quarter.
- **Per record:** about 0.31 s. **Fixed:** about 14 s (start, load, the index, re-hashing the cached
  shards). Records are most of a pass, so one process for many passes would save little.
- **64 records cut a pass to a third, but they score different records:** 3.112 against 2.954, a
  0.16 shift. Closers compare models on the same records, so what matters is whether the differences
  between models hold at 64. Next: score a few known models (code-5's and diloco-1's rounds) at 64 and
  compare their gaps with the 256-record ones.
