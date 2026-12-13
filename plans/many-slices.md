# Many slices: merging work from hundreds of contributors

The user (2026-12-13): the goal has always been about 500 contributors, slow computers counting.
That means a round merges units from many corpus slices, not six, and a
slice may lean heavily on one language: alice, bob and carol on one slice, three others on another,
and so on. How those merge is the question the soak hasn't been in a position to ask until now.
It is a requirement, not an option: if merging many slices throws the work away, 500 contributors
add nothing.

## What we know (the code series, 20M, six units, 2026-12-12/13)

All scored with the ladder's `make yardstick` (code-2 round 0's held-out records, four languages).

- **Skew didn't hurt, at six units.** code-2's units were one language each and a round kept 33% of
  lockstep's drop. code-4's units were mixed and kept 32%. Language-pure units merged no worse.
- **The mean's loss is direction, not length.** The round-0 sweep (ladder
  plans/outer-step-experiment.md, 1): stepping 0.5x to 2x along code-5 round 0's mean, from code-4's
  final merge (3.185), was flat from 1 to 1.6 (3.139 to 3.142). Each unit dropped its own held-out
  loss 0.19-0.32. The plain mean of the six dropped the yardstick 0.046.
  Either the units' deltas cancel, or they learned little that's general; the units' own
  yardstick (below) tells which.
- **Momentum across rounds recovers some of it.** diloco-1, DiLoCo's outer step (Nesterov, lr 0.7,
  mu 0.9) from the same model, the same six mixed units:

  | round | go | python | rust | ts | mean | drop |
  |---|---:|---:|---:|---:|---:|---:|
  | 0 | 3.069 | 3.090 | 3.241 | 3.113 | 3.129 | 0.056 |
  | 1 | 3.023 | 3.023 | 3.185 | 3.036 | 3.067 | 0.062 |
  | 2 | 2.940 | 2.960 | 3.125 | 2.956 | 2.995 | 0.072 |
  | 3 | 2.832 | 2.881 | 3.041 | 2.864 | 2.904 | 0.091 |

  The drops grow round on round, though the loss is lower: what the units agree on accumulates,
  what they disagree on averages away. Evenly across languages (go -0.24, python -0.21, rust -0.20,
  ts -0.25 over four rounds). Not yet against a control: code-5 (plain mean, same start) resumed
  2026-12-13 and scores when it ends; code-4's per-round drops wander by about 0.02.

Earlier, on waldito's tiny byte models (2026-09, ~/.waldo/waldito/skill-split/ and diloco/):
- **Splitting by skill failed outright** in post-training: contributors each on one skill, merged by
  mean once (0/334 held out), by task arithmetic (0/334) or every round (7/334), against 224/334 for
  random shards of the same mix. Rung-0 pretraining's language units only lost a third; a slice
  that's one *task* rather than one *language* may be much worse.
- **DiLoCo lost to the plain mean** at five contributors and five rounds (279/321 against 308/321).
  diloco-1 points the other way at 20M on pretraining; the control decides.
- **Serial steps matter**: at 72 steps a round, neither merge learned; at ~214, both did. Many slices
  must not mean thinner units.

## Why many slices is harder

A plain mean of N unit deltas gives each 1/N of the step. Where they agree that costs nothing;
where they point different ways (different languages, different repos) each contributes about 1/N
of what it learned. Six units already keep a third. Five hundred is the worry, and language-heavy
slices make the deltas disagree more.

## Levers, cheapest first

1. **Don't make skewed slices.** The relay decides slicing; plan v2's mixed units already spread
   languages across every unit. Contributors are shards, not skills.
2. **Merge replicas first.** Contributors on the same slice are replicas: their deltas mostly agree,
   so averaging them lowers noise without diluting. Dilution happens only across slices: tens of
   groups, not 500 people. A two-level merge (within a slice, then across) is a relay and plan
   change, not a waldo one.
3. **Outer momentum** (above): whatever all slices agree on accumulates over rounds. The DiLoCo paper
   reports it holding up with non-i.i.d. worker shards, converging somewhat slower; worth checking
   against the paper before leaning on it.
4. **Rotate slices across rounds.** A group on Go-heavy data this round gets Rust-heavy next, so
   over rounds every group's data is mixed even when a round's isn't.
5. **Shorter rounds.** Fewer inner steps, less drift between slices before each merge, more syncs
   (arm C's half-length rounds in the outer-step plan test this at six units).

## The experiment: retention against the number of slices

Offline, like the sweep: no relay, units trained by hand from code-4's final merge, merged by
hand, scored with the yardstick. One GPU, after code-5 ends.

- **A pool of 12 units**, each on its own slice, v2's full size (341 steps x 32 sequences): thinner
  units would test too few serial steps instead (waldito's 72-step rounds learned nothing). A pool
  costs about two rounds of GPU time, roughly ten hours; 24 later if the curve is worth extending.
- **Merge nested subsets of the pool**: 3, 6, 12 units, the plain mean (and the outer step at
  diloco-1's lr x (1 + mu) = 1.33, for one shot). Merges cost minutes, so one pool gives the whole
  curve.
- **Two pools**: mixed slices (as v2's units) and language-heavy slices (each slice mostly one
  language, the way contributors would bring their own repos).
- **Read it as:** the units' tokens grow with K. If the merge's drop grows with K, more slices add
  learning. If it stays flat, adding slices only averages out, and that's the dilution 500 would hit.
  The gap between the two pools is what skew costs.
- **Then, if dilution shows:** the same pool merged two-level (replicas first: train some slices
  twice with different seeds) and, in rounds, with momentum.

Who: waldo-dev writes the unit composes (from join's own, `mergeCompose` and the unit compose in a
closer's work dir) and a slicing script for the two pools; the Mac trains, merges and scores.

## Steps

- [ ] The units' own yardstick (code-5's six round-0 units alone): cancel or don't generalize.
- [ ] code-5 rounds 1-3 scored: the control for diloco-1.
- [ ] The pools' composes and slicing (waldo-dev).
- [ ] Train both pools; merge at 3, 6, 12; yardstick.
- [ ] Decide the levers the relay needs (slicing rules, two-level merges, rotation) from the curve.
