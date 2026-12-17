# c, the outer step: an experiment, not a base

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

The user (2026-12-12): enough odd moves have gone into the code series that it's no longer a clean
pretraining base; it's an experiment, and spending time and GPU to measure the methods is fine.
So c is run to answer a question, and each arm starts where it answers it best.

**The question:** b showed one round of join keeps about a third of lockstep's drop on the same
tokens, whatever the split (docs/experiments/mixed-units.md, "b's result"). Does DiLoCo's outer step keep
more, and how much of the gap to lockstep is real once lockstep gets no more serial steps than a
unit does?

Every arm starts from code-4's final merge (3.185 on the yardstick, kept in the baseline's home)
on version 2's six mixed units, and is scored with `make yardstick`.

## 1. Round 0's sweep: how far past the mean (cheap)

From a base, before any momentum builds, the outer step at learning rate lr and momentum mu moves
lr x (1 + mu) along the units' mean delta: 1.33 at DiLoCo's 0.7 and 0.9, 1 for the plain mean.
That one scale is what the waldito caution was about, and round 0's units can test it for nothing
but merges: train them once, then merge them at several scales.

- Arm A is code-5 (below), and its round 0 trained the six units: waldo-code-5-r0000-mix-N-<identity>,
  mix-1 alice, mix-2 bob, mix-3 carol, mix-4 carol, mix-5 alice, mix-6 bob, each in its trainer's
  store under /var/tmp/waldo-join/code-5/. They're pruned once code-5's round 1 is decided, so
  the Mac copies them into the baseline's home first, as it copies merges.
- By hand, with the join-diloco build (waldo-a26c4e4), a compose per scale s, as join writes a
  round's merge compose (`mergeCompose` in internal/join/work.go; a closer's own is in its work
  dir's `composes/`): `base.merge` over the six units, each weighted 11173888, then
  ```
    outer:
      method: diloco-nesterov-f32-v1
      momentum: 0
      learning_rate: <s>
      previous: <code-4's final merge, as the compose names models>
      carry_momentum: false
  ```
  s at 0.5, 1, 1.33, 1.6, 2. At s 1 it's the plain mean (MergeOuter at mu 0 and lr 1 writes Merge's
  bytes), so its yardstick should match code-5 round 0's merge (waldo-code-5-r0000-merge-c7f15f86e805):
  a check on the sweep itself.
- The yardstick on each. Minutes a merge, no training.

The merge records already hint at the gap: each unit's own training dropped its held-out loss
0.19-0.32, and the plain mean of the six dropped it 0.03-0.06.

**The sweep's result** (the Mac, 2026-12-12; composes in ~/.waldo/baseline/sweep/, waldo-a26c4e4),
from code-4's final merge at 3.185:

| scale | go | python | rust | ts | mean | drop |
|---:|---:|---:|---:|---:|---:|---:|
| 0.5 | 3.106 | 3.119 | 3.257 | 3.132 | 3.154 | 0.031 |
| 1 | 3.088 | 3.105 | 3.244 | 3.117 | 3.139 | 0.046 |
| 1.33 | 3.085 | 3.104 | 3.244 | 3.115 | 3.137 | 0.048 |
| 1.6 | 3.089 | 3.107 | 3.249 | 3.121 | 3.142 | 0.043 |
| 2 | 3.104 | 3.122 | 3.264 | 3.139 | 3.157 | 0.028 |

Scale 1 matches code-5 round 0's own merge to the third decimal in every language: the sweep checks.
The curve is flat from 1 to 1.6, best at 1.33 by 0.002. Stepping further along the mean's direction
recovers almost none of the gap, so a one-shot scale isn't the lever. DiLoCo's 0.7 x 1.9 = 1.33
already sits at the best, so the sweep picks no other lr for arm C. Whatever the outer step gains
has to come from momentum across rounds (arm B).

What the sweep can't say is why the mean keeps so little. Two readings, and a cheap test between them:
- **The units' deltas cancel in the mean**: each unit learns something general, but six different
  directions average down.
- **The units learn little that's general**: a unit's 0.19-0.32 drop is on held-out records from its
  own repos, and doesn't carry to the yardstick's four languages.

**The test: the yardstick on each of the six round-0 units alone** (saved in the baseline's home;
minutes each, no training). If units score well below the mean's 3.139, the mean throws away what
they learned: the lever is how often units sync, or momentum. If they score near or above it, each
unit learns little that's general in 341 steps of 32 sequences: the lever is the inner loop, not the merge.

**Its result (the Mac, 2026-12-13): neither. Each unit drifts to its slice, and the mean makes it general.**

| unit | go | python | rust | ts | mean |
|---|---:|---:|---:|---:|---:|
| mix-1-alice | 3.071 | 3.284 | 3.420 | 3.420 | 3.299 |
| mix-2-bob | 3.310 | 3.314 | 3.376 | 3.278 | 3.320 |
| mix-3-carol | 3.307 | 3.293 | 3.419 | 3.282 | 3.326 |
| mix-4-carol | 3.216 | 3.187 | 3.494 | 3.362 | 3.315 |
| mix-5-alice | 3.212 | 3.264 | 3.505 | 3.152 | 3.283 |
| mix-6-bob | 3.309 | 3.281 | 3.169 | 3.356 | 3.279 |
| their average | | | | | 3.304 |

Every unit alone is worse than the base it started from (3.279-3.326 against 3.185), and the plain
mean of the six (3.139) beats each by 0.14-0.19. A unit gains on its strongest language (mix-1 go
3.071, mix-6 rust 3.169) and loses on the rest. The units are mixed, so the yardstick's four
languages are all in every unit's data; what each overfits is its own repos. So the merge isn't
throwing away general learning: averaging cancels each unit's drift toward its slice, and what's
left is what they share. That points at drift per round as the lever: half-length rounds (arm C).
(`make drift` says otherwise: it's the restart; see its result below.)

One caveat: a unit also restarts AdamW and a 32-step warmup each round. If part of its loss on the
yardstick is that jolt rather than drift, half-length rounds double it. The slices pools can tell,
since their units train locally and keep their checkpoints (every 64 steps): the yardstick on one
unit's checkpoints, if waldo scores a checkpoint, shows whether it's worse than the base from the
first checkpoint (the restart) or slides away step by step (drift).

Waldo can't score a checkpoint (only `model chat` picks one, and only from an interrupted run), so
the measure retrains instead (2026-12-13): `make drift SWEEP=...` trains mix-1 again from code-4's
final merge by code-5's own seeds at 32, 85 and 170 steps, and scores them beside mix-1-alice
itself at 341 (3.299); about 45 minutes. Under the cosine schedule a short unit isn't the long one's
checkpoint, but each is a whole unit at that budget, and 170 steps is exactly arm C's unit.
- **Near or below the base (3.185) at 32 and 85, rising with steps:** drift; arm C's units drift
  less and its rounds should help.
- **Well above the base already at 32:** the restart costs on its own (AdamW's fresh moments, the
  warmup); half-length rounds pay it twice as often, and arm C may lose for that reason alone. Then
  a warmup of 16, or none, is the next arm before shorter rounds.
- **Flat from 85 to 341:** the drift is done early; shorter rounds don't reduce it.

**Its result (the Mac, 2026-12-14): the restart, not drift.** mix-1 by code-5's seeds, from code-4's
final merge (3.185):

| steps | go | python | rust | ts | mean |
|---:|---:|---:|---:|---:|---:|
| 32 | 3.322 | 3.370 | 3.499 | 3.451 | 3.411 |
| 85 | 3.223 | 3.357 | 3.473 | 3.425 | 3.370 |
| 170 | 3.148 | 3.299 | 3.430 | 3.402 | 3.320 |
| 341 (code-5's own unit) | 3.071 | 3.284 | 3.420 | 3.420 | 3.299 |

The unit is already 0.23 worse than its base after 32 steps, and it gets better with every step after,
in every language, its weaker ones too. So "Its result" above read it wrong. A unit doesn't slide
away from the base toward its slice. It jumps away at the start, as AdamW starts with no moments and
the warmup climbs to the full peak of 0.0006, and then it spends the round climbing back. It ends
nearest its heaviest language (go), but it never gets back to the base. The merge cancels much of
the jump: the six units' jumps point different ways, and the mean (3.139) lands below the base.

A caveat: the 32-step unit is all warmup (`warmup_steps: 32`), and each budget has its own cosine
schedule, so a short unit ends at a higher lr than the long one's checkpoint would. These aren't one
run's checkpoints. The trend still goes one way.

So half-length rounds would hand the merge worse units (3.320 at 170 against 3.299 at 341), and they
would jump twice as often. The lever is the inner loop's restart ("Arm C as decided again", in 2).
The slices pools inherit the same jump: their table's unit row will sit above the base, and only a
merge's row says whether slicing helps.

If 1.33 loses to 1 here, as in waldito, arm 3's lower lr should be picked from this curve.

## 2. Rounds with momentum (a day an arm)

Segments of four rounds from code-4's final merge (runs/code-4/rounds/round-0003/merges/bob.yaml),
the plan's `merge:` the only difference:

| arm | segment | merge |
|---|---|---|
| A, the control | code-5, rolled by the relay | none: the plain mean |
| B, DiLoCo's | diloco-1 | `{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}` |
| C | diloco-2 | the units' peak lr halved, 0.0003; its merge as A or B, whichever wins ("Arm C") |

B and C are written with `relay.py branch` (ae2225d): code-5's run file with only the name and the
`merge:` line changed (checked against the runs repo: join-diloco's `LoadRun` reads diloco-1's).
```
./relay.py branch diloco --from runs/code-4/rounds/round-0003/merges/bob.yaml --name diloco-1 \
    --merge '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}'
```
then commit and push it, and `./relay.py announce diloco runs/diloco-1`; diloco-2 the same once the
sweep picks its lr, announced behind it so it runs next. When code-5 ends, alice, bob and carol
restart on `https://<relay>/runs/diloco`, with `--waldo` the join-diloco build. The code series
rolls code-6 meanwhile with no one in it; `relay.py finish code` would stop that, if it matters.

Each segment's momentum starts at 0 and carries from round 1: four rounds is the momentum's whole
run, so a longer segment (six rounds) would show more of it, at a day and a half an arm.

**diloco-1's result (arm B; the Mac, 2026-12-13)**, from code-4's final merge at 3.185:

| round | go | python | rust | ts | mean | drop |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 3.069 | 3.090 | 3.241 | 3.113 | 3.129 | 0.056 |
| 1 | 3.023 | 3.023 | 3.185 | 3.036 | 3.067 | 0.062 |
| 2 | 2.940 | 2.960 | 3.125 | 2.956 | 2.995 | 0.072 |
| 3 | 2.832 | 2.881 | 3.041 | 2.864 | 2.904 | 0.091 |

- **The drops grow each round, at a lower loss**: 0.281 over the segment. The plain mean's drops
  didn't grow: code-4's rounds 1-3 dropped 0.053, 0.045, 0.069 (0.167), at a higher loss, where
  drops come easier. Momentum keeps what the units agree on across rounds, and it's even across the
  languages. The verdict waits on code-5 (A: plain mean, same start), resumed 2026-12-13.
- **A noise estimate, for free:** round 0 is the outer step at fresh momentum, scale 1.33, as the
  sweep's 1.33 was, on the same base; only the seed differs (the segment's name). 3.129 here, 3.137
  in the sweep: about 0.01 between seeds. Arms that differ by much more than that aren't seed noise.
- **What the segment boundary costs:** a segment's round 0 starts its momentum at 0, so a new
  segment after diloco-1 throws away what three rounds built, and its first drop falls back toward
  0.056. If A confirms B, carrying momentum into the next segment (or longer segments) is the next
  arm, not another lr. Built (2026-12-13; join-diloco 1600b20): `across_segments: true` in a plan's
  `merge`. Its measure, one round of units: a segment from diloco-1's final merge, carried, and
  its round 0 units merged again by hand with `carry_momentum: false`, fresh, for the yardstick:
  ```
  ./relay.py branch diloco --from runs/diloco-1/rounds/round-0003/merges/<a closer>.yaml --name diloco-3 \
      --merge '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7, across_segments: true}' \
      --rounds '{pretrain: 1}'
  ```

**code-5's result (arm A; the Mac, 2026-12-14): B wins.** The plain mean from the same start:

| round | code-5 (A) | diloco-1 (B) |
|---:|---:|---:|
| 0 | 3.139 | 3.129 |
| 1 | 3.109 | 3.067 |
| 2 | 3.060 | 2.995 |
| 3 | 3.012 | 2.904 |

DiLoCo's step is ahead by 0.108 after four rounds, ten times the seed noise. Its lead grows every
round (0.010, 0.042, 0.065, 0.108) as its momentum builds. So arm C's merge is B's.

One-round merges of the slices pools (docs/experiments/slices-results.md) add a caution. With no momentum, the
outer step at 1.33 helps mixed units a little (0.009 at 12) and hurts language-heavy units (0.036
at 12, 0.069 at 4). Scaling the mean delta scales the units' disagreement as well. diloco's units
are mixed, so this doesn't touch B's result, but a relay that deals skewed slices would make the
step riskier.

**Arm C.** The sweep left the outer lr where DiLoCo has it, so C varies something else, picked
by the units' yardstick. The first units in (2026-12-13): mix-1-alice 3.299, mix-2 3.320, both
worse than the base they started from (3.185) and far worse than the six's mean (3.139). If the rest agree, a unit
alone learns its slice and loses ground elsewhere, and the mean is what makes it general. That's a
third case beside the two below, and it argues for shorter rounds (less drift from the base per
unit) over the inner loop. Decided when all six are in:
- Units well below the mean: **half-length rounds**, 8 rounds of 170 steps, the same tokens. Units
  drift less before each merge, at twice the closing (15-45 minutes a round). Plain mean, so it
  compares with A; with B's step too, if B beats A.
- Units near the mean: **the inner loop**. Units restart AdamW and a 32-step warmup every round, at
  batch 32 against lockstep's 128. Larger batches at fewer steps, or a unit's optimizer state carried
  between rounds, before any more merge arms.

**Arm C as first decided (2026-12-13), and dropped on drift's result: half-length rounds**, since the units drift to their slices (1,
"Its result"). Eight rounds of 170 steps from code-4's final merge, 1,360 steps a unit against
A's and B's 4 x 341 = 1,364: the same tokens, merged twice as often. One variable against
whichever of A and B wins, so its merge is the winner's, settled when code-5 is scored:
```
# B beat A: DiLoCo's step, compared with diloco-1
./relay.py branch diloco --from runs/code-4/rounds/round-0003/merges/bob.yaml --name diloco-2 \
    --merge '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}' \
    --rounds '{pretrain: 8, tokens_per_round: 5570560}'
# A held: the plain mean, compared with code-5 (drop --merge)
```
Dry-run on the runs repo: code-5's run file with three lines changed (name, merge, rounds), and
join-diloco reads it as 8 rounds of 170 steps. Two things change with it, beside the drift: the
32-step warmup is 19% of a unit instead of 9% (the restart caveat above), and closing happens twice
as often (15-45 minutes a round: 1-3 hours more over the segment). The run file's comment above `rounds` still
describes 4 rounds of 341 steps; the `rounds` line is what counts.

**Arm C as decided again (2026-12-14): the units' peak lr halved, 0.0006 to 0.0003**, since a unit's
loss comes from the restart (1, drift's result). The rounds stay A's and B's, 4 of 341 steps. Each
round, a unit restarts AdamW and climbs back to the full peak lr, as if it were starting from scratch.
In DiLoCo the inner schedule runs once over the whole training, and each worker keeps its optimizer.
Three ways to soften the restart:
- **A lower peak lr.** It's one line of the run file. It shrinks both the first jump and how far the
  unit wanders after it. This is arm C.
- **A longer warmup.** It softens only the first steps. At 341 steps, well past warmup, the unit is
  still 0.11 above its base.
- **AdamW carried between rounds.** It needs join and waldo to move a unit's optimizer state with its
  submission, since packages carry no checkpoints and a unit's next round can go to another identity.
  It's worth building only if the lower lr shows the restart is the lever.

B won (code-5's result, above), so write it with DiLoCo's step, as diloco-1, then change the one line by
hand in the clone, before review:
```
./relay.py branch diloco --from runs/code-4/rounds/round-0003/merges/bob.yaml --name diloco-2 \
    --merge '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}'
# then, in runs/diloco-2/run.yaml, the pretrain stage's parameters: learning_rate: 0.0003
```
The relay checks a branch only as it writes it, and joiners read the run file as it is. The units'
compose takes the stage's parameters, so the line carries through.

**Stop after round 0 unless it wins by more than the noise.** Put diloco-2's round-0 merge on the
yardstick beside diloco-1's round 0 (3.129). Both start from code-4's final merge with the same step,
so round 0 alone answers "does a lower inner lr make a better merge?".
- **3.119 or lower:** let it run its four rounds.
- **Higher:** end the segment there, after about 5 hours rather than a day. A tie within the seed
  noise (0.01) also stops it: the lr isn't the lever at this size.

A caveat: a unit's seed comes from the segment's name (`pieceSeed(plan.Name, round, unit)`), so
arms see the same records in different orders. If the arms' differences are near round-to-round
noise (b's rounds 1-3 dropped 0.045-0.069), a plan field naming the seed would make them see the
same order; that's a small change to join, worth it only then.

## 3. Lockstep at a unit's serial steps (about ten hours)

The sync baseline trained 512 steps of 128 sequences; a round of units, 341 steps of 32 each, six
units: the same tokens (65,536 and 65,472 sequences) but 1.5x the serial steps. A second baseline,
`train-sync.yaml` at 341 steps of 192 sequences from code-4's final merge, gives lockstep the same
serial steps and tokens as one round: the drop the outer step is chasing. It should also leave out
the yardstick's held-out records (about a tenth of them were in the first baseline's training).

## Order

B first: diloco-1 has run since 15:24 CST 2026-12-12 (runs repo c523452), alice, bob and carol on
/runs/diloco with `--waldo` waldo-a26c4e4. code-5 (A) is paused in round 1: its round 0 units and
merge are saved, the relay won't roll it, and join prunes code-4, not code-5. It resumes after
diloco-1, the three restarted on /runs/code. Both start from code-4's final merge, so the order
doesn't matter. Then C. The matched lockstep (3) whenever the GPU has a gap. One GPU: arms run one
at a time, on `--waldo` builds. Nothing waits on waldo's main (status.md, "The order").

## Steps

- [x] The user reads this (2026-12-12): go, on `--waldo` builds.
- [x] `relay.py branch` (ae2225d).
- [x] code-5's round 0 units kept; the sweep and its yardstick (the Mac, 2026-12-12): flat from 1 to 1.6.
- [x] diloco-1 written, announced, running (2026-12-12).
- [x] The yardstick on each of code-5's six round-0 units alone (1, "The test"; 2026-12-13): each
  worse than its base, the mean better than all: drift to the slice. Arm C: half-length rounds.
- [x] diloco-1 ended; the yardstick on each of its rounds (2026-12-13): drops growing, 0.056 to 0.091.
- [x] code-5, resumed 2026-12-13: the yardstick on each of its rounds, beside diloco-1's (2026-12-14):
  B ahead by 0.108, its lead growing every round.
- [x] Arm C picked: half-length rounds; `relay.py branch --rounds` writes it (2026-12-13).
- [x] `make drift` (the Mac, 2026-12-14): the restart, not drift. Arm C again: the units' peak lr
  halved, 4 rounds of 341 steps; half-length rounds dropped.
- Open, in plans.md: diloco-2 written with B's merge and `learning_rate: 0.0003`, announced now that code-5 and the
  slices pools are done; stopped after round 0 unless its merge is at 3.119 or lower.
- Open, in plans.md: The matched lockstep baseline, from code-4's final merge: drops compare only at one starting
  loss, and the first baseline started from code-3's (3.522).
