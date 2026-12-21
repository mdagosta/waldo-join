# The merge keeps a quarter of a round

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

code-1's rounds 1-4 (2026-12-08), held-out loss per unit, the units by language and the merge a
plain mean of four (`weighted-mean-f32-v1`):

| round 1    | start | unit  | merged |
|------------|-------|-------|--------|
| go         | 6.512 | 5.256 | 6.166  |
| python     | 6.783 | 5.293 | 6.452  |
| rust       | 6.811 | 5.386 | 6.518  |
| typescript | 6.827 | 5.405 | 6.404  |

Mean: start 6.734, units 5.335 (-20.8%), merge 6.385 (-5.2%), so the merge keeps
(6.734 - 6.385) / (6.734 - 5.335) = 25% of the units' drop; rounds 2-4 kept 29%, 31%, 31% (round 4:
start 5.626, units 4.573, merge 5.300). As if each unit's update were averaged with three that
don't help its language. "Kept" overstates the loss, though: each unit is a specialist scored on its
own language, which no single model matches.

The user's order (2026-12-08), each a segment or two; nothing changes code-1 or code-2 until the
user picks:
- [x] a. **The baseline**: one model, no join, the four languages mixed, as many tokens as a round's
  four units, scored on code-2 round 0's held-out records beside that round's merge. It says how
  far below "good" the merge really is; if it's close, the rest can wait. Below.
- [x] b. **Mixed units**: each unit a slice of every language (tools/rung0.py's layout; no waldo
  change). And a unit count for the round's tail: code-1 has four units for three identities, so
  each round one identity trains two back to back while the other two sit idle (round 3: python,
  rust and go in by 05:39, 05:58, 07:04; alice's typescript, claimed 05:39, 59% at 07:22), about
  1.5-2 h of a ~4.5 h round with two of three GPU shares idle. A count that divides by the
  identities (3 or 6), or more, smaller units, so the tail is short.
- [x] c. **DiLoCo's outer step**: Nesterov momentum ~0.9 on the averaged delta, outer learning rate
  ~0.7, as a second named merge method beside `weighted-mean-f32-v1`, its momentum carried with the
  merge.

Not tuned to code: the unit layout stays the plan author's choice and the merge method a named plan
field; DiLoCo's settings come from its paper, not from our curve, so a run on another corpus (say
English legal text split by jurisdiction) gets the same choices.

## a. The baseline

`merge-baseline/` holds its composes, written by join's own `unitCompose` from the rung's template
with the run named code-2, so they're what join would cut:
- `train.yaml`: unit `all` (every unit's repos, as the bootstrap takes them) from code-1's final
  merge, `waldo-code-1-r0004-merge-be3cc33fb133`, for 2,048 steps: 4 units x 512 steps x 32,768
  tokens, 64M tokens, a round's four units' worth. The same parameters as a unit, the learning rate
  schedule over 2,048 steps rather than 512.
- `probe-<unit>.yaml`: code-2 round 0's four probes as its closers cut them (the unit's
  `evaluation_seed` and data, 16,384 tokens, `--evaluate-only`), naming the baseline,
  `baseline-code-2-r0000-mixed`.

Its own waldo home, so join's pruning can't touch it. On the Mac, beside alice, bob and carol (it
shares the GPU, so the soak's rounds run slower while it trains):

```
# Once, before code-2's round 0 merges: then join's segment rule deletes code-1's models.
mkdir -p ~/.waldo/baseline/models
cp ~/.waldo/join/alice/waldo-config.json ~/.waldo/baseline/
export WALDO_CONFIG=~/.waldo/baseline/waldo-config.json
# Her budget, not the live level copied with it: her thermostat sets 0 while she's paused or hot.
waldo config set gpu.throttle "$(jq -r .throttle ~/.waldo/join/waldo-join.json)"
waldo config set model.root ~/.waldo/baseline/models
cp -R ~/.waldo/join/alice/models/waldo-code-1-r0004-merge-be3cc33fb133 ~/.waldo/baseline/models/
waldo model list    # the merge, and nothing else

# The run: the one command.
waldo model train baseline-code-2-r0000-mixed data/merge-baseline/train.yaml

# Scoring, once it's trained: each unit's held-out loss.
for unit in go python rust typescript; do
  waldo --json model train baseline-code-2-r0000-mixed data/merge-baseline/probe-$unit.yaml --evaluate-only
done
```

`waldo` is the `--waldo` build the joiners run; the merge may sit under its name with `-<sha12>`
in a home that fetched it rather than closed it. Two checks before reading the result:
- The probes' `evaluation_seed`s match the closers' own:
  `grep evaluation_seed ~/.waldo/join/*/work/code-2/composes/*-probe-*.yaml`, once round 0 closes.
- Beside it, code-2 round 0's merge on the same records: its merge record's `merged_loss` per unit,
  if the closers ran join-utils 7f7f996 or later; otherwise each probe with the merge's name in
  place of the baseline's.

Two biases, both small, both in the baseline's favour:
- **The mix**: `all` takes the languages in the corpus's own proportions (TypeScript the largest),
  where the round gives each language a quarter, so the mean over four units weighs them unlike the
  baseline's training.
- **Held-out records**: each unit holds out by its own `evaluation_seed`, and `all` by another, so
  the baseline may train on records a unit holds out: 64M of the four languages' ~630M tokens, so
  about a tenth of them, seen once.

Two baselines ran (the Mac, 2026-12-08 to 12-10), both from code-1's final merge, both 64M tokens,
scored with the probes above on code-2 round 0's held-out records (every `evaluation_set` sha256
matches the merge record's):
- **serial**: `train.yaml`, 2,048 steps at batch 32 (12-08 17:12 to 12-09 04:07).
- **sync**: `train-sync.yaml`, the same at batch 128 (`gradient_accumulation_steps` 16) for 512
  steps, `checkpoint_every` 16: what four identities in lockstep would do in a round's steps
  (12-09 ~19:00 to 12-10 04:57). Rebuilt here from the Mac's note; the Mac's own is
  `~/.waldo/baseline/train-sync.yaml`.

| code-2 round 0 | start | unit  | merge | sync  | serial |
|----------------|-------|-------|-------|-------|--------|
| go             | 5.409 | 4.394 | 5.016 | 4.095 | 3.584  |
| python         | 5.260 | 4.091 | 4.873 | 4.152 | 3.671  |
| rust           | 5.543 | 4.379 | 5.140 | 4.349 | 3.853  |
| typescript     | 5.211 | 4.276 | 4.845 | 4.156 | 3.665  |
| mean           | 5.356 | 4.285 | 4.968 | 4.188 | 3.693  |

Drops from the start: merge 0.387, sync 1.167, serial 1.662.
- **Parallel's own price** (sync against serial): sync gets 70% of serial's drop. Accepted.
- **Join's price** (merge against sync): the merge gets 33% of what lockstep gets on the same tokens
  and steps, 4.97 against 4.19. That's the headroom b and c aim at.
- **Language units don't win their own language**: sync, one model on every language mixed, beats
  each specialist on its own (go 4.095 against go's unit 4.394; all four). Splitting by language
  buys nothing here, so mixed units (b) look free.

## After the baseline: the user's choices (2026-12-10)

- **One yardstick for everything after**: code-2 round 0's four probes, with the model name
  swapped, score every later merge on the same records, so b and c compare with each other and
  with the 4.188 / 3.693 baselines across segments, whose own held-out sets differ (join seeds them
  by segment, round and unit). Planned in [mixed-units.md](mixed-units.md).
- **b first, alone**: mixed units, a new plan version; a segment, then the yardstick.
  [mixed-units.md](mixed-units.md).
- **c on its own branch**: `join-diloco`, off join-utils, a second named merge method. Its plan is
  on that branch, `docs/JOIN-DILOCO-PLAN.md` in waldo.

A plan before code: the user reads both before either runs.
