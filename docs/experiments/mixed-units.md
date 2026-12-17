# Mixed units, and one yardstick for every merge after

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

From [merge-keeps-a-quarter.md](merge-keeps-a-quarter.md): code-2 round 0's merge is 4.968 where four
identities in lockstep would be 4.188 and one model alone 3.693, all from code-1's final merge on
64M tokens. And one model on every language mixed beats each language's own unit on that language,
so splitting by language buys nothing. The user's choices (2026-12-10): a yardstick first, then
b alone (mixed units, no waldo change), then c on its own branch (DiLoCo, waldo's `join-diloco`).
A plan before code: the user reads this before any of it runs.

## The yardstick

Every merge after is scored on the same records: code-2 round 0's four probes,
`data/merge-baseline/probe-<unit>.yaml`, with `base.model` swapped for the merge. The segments' own
held-out sets differ (join seeds each by segment, round and unit), so their losses don't compare
across segments; these do, with each other and with the baselines.

- `tools/yardstick.py <model>`: for each probe, a copy naming `<model>` as its base, then
  `waldo --json model train <model> <copy> --evaluate-only`, as join's closers score; prints each
  unit's `heldout_loss` and the mean, beside the baselines' 4.188 (sync) and 3.693 (serial).
- It checks each answer's `evaluation_set.sha256` against `data/merge-baseline/yardstick.json`,
  the four from code-2 round 0's merge record, and refuses a mismatch: a probe that scores other
  records isn't the yardstick. The Mac's Claude fills in the four once (it has the record).
- `make yardstick MODEL=<name>`, with `WALDO_CONFIG` naming the home that holds the model.
- Join prunes every merge but a segment's final one, and that one once the next segment's round 0
  is agreed. So a merge to measure is copied into the baseline's home first, as 1a's was:
  `cp -R ~/.waldo/join/alice/models/<merge> ~/.waldo/baseline/models/`, then
  `WALDO_CONFIG=~/.waldo/baseline/waldo-config.json make yardstick MODEL=<merge>`.
- A test first, with a fake waldo as the tests have: the copy names the model as its base and
  nothing else changes; a mismatched sha256 is refused; the mean is the four's.

## b. Mixed units

Each unit a share of every language's repos, so a unit's update helps every language the merge is
scored on, and a unit count that divides by the identities, so a round has no tail (item 3 of the
Mac's last note: four units for three identities left one training two back to back while two sat
idle, 1.5-2 h of a ~4.5 h round).

- **The layout**: `tools/rung0.py --mixed 6 --tokens data/repo-tokens.json` deals the repos into
  units `mix-1` to `mix-6`: each language's repos (go, python, rust, typescript), largest first by
  their kept tokens, each to the unit holding the fewest tokens of that language, ties to the unit
  with the fewest in all. It's reproducible, and every unit gets a share of every language. No
  waldo change: units are still lists of repos. (Dealing by name, the plan's first idea, failed
  the check below; see "Repo sizes".)
- **The count**: 6, so each of alice, bob and carol trains two a round, and the last to finish is
  at most one short unit behind. 3 would work too, with longer units and a longer tail if one
  identity is slower.
- **The tokens**: a round stays 64M, so it compares with the baselines step for step:
  `tokens_per_round: 11173888`, 341 steps of 32,768 tokens a unit (6 x 341 = 2,046 steps, 0.1%
  under 2,048).
- **The gate**: its `heldout_loss_at_most` is a map by unit, and the units change names, so the map
  becomes `{mix-1: 0.5, ..., mix-6: 0.5}`, still out of reach as plan version 1 has it.
- **Repo sizes**: the check, on each repo's kept tokens (`make repo-tokens`, from the manifest's
  five shards, into `data/repo-tokens.json`), was: if one unit has more than twice another's of a
  language, deal another way. Dealing by name failed it badly: one unit had 0.5M of Rust and
  another 49.5M (103x), and Go 4.9M against 69.8M. Largest first, in turn, still left Rust at 8x.
  One repo per language is bigger than an even share (kubernetes 57M of Go's 188M, rust-lang/rust
  44M of Rust's 114M, microsoft/vscode 38M of TypeScript's 176M), so no deal gets under 2x
  everywhere; the dealt units put each giant in a unit of its own and even out the rest:

  | unit | go | python | rust | typescript | all | repos |
  |---|---:|---:|---:|---:|---:|---:|
  | mix-1 | 56.6M | 23.5M | 16.0M | 27.5M | 124M | 19 |
  | mix-2 | 36.6M | 23.5M | 13.4M | 27.5M | 101M | 23 |
  | mix-3 | 23.8M | 23.5M | 13.7M | 27.5M | 89M | 25 |
  | mix-4 | 23.8M | 25.6M | 13.6M | 27.5M | 91M | 21 |
  | mix-5 | 23.8M | 23.5M | 13.4M | 38.1M | 99M | 18 |
  | mix-6 | 23.8M | 23.5M | 43.9M | 27.5M | 119M | 26 |

  Every unit holds 13M or more of each language, more than the 11M it trains a round, and a
  round's mix (each unit's share, averaged) matches the corpus: go 30%, python 23%, rust 18%,
  typescript 28-29%.
- **A new plan version** (ADR 0006): `series/code/base-20m/run.yaml` rewritten by
  `make rung0 MIXED=6`, `series/code.yaml` at `version: 2` with the template's new sha256
  (`make pin`), signed by the user. It takes effect at the next roll; the merge method stays
  `weighted-mean-f32-v1`. The parked "plan version 2" in [ladder.md](../ladder.md) (the real gate,
  the provider, replicas) stays parked and becomes version 3; this version changes only the units,
  their tokens and the gate's keys.
- **Tests first**: `rung0.py --mixed 6` on a small manifest gives the dealt units, the same twice;
  without `--mixed`, the language units as now.

## Measuring b

The yardstick on b's first round: its base (the merge b's segment starts from) and its round 0
merge, both copied into the baseline's home before they're pruned. b's drop on 64M tokens is
compared with the language units' at about the same loss: the yardstick on the last two merges of
the segment before b (copied before the roll), since drops shrink as the loss falls and code-2's
0.387 was from 5.356. If b's first round keeps much more of a round, a sync baseline from b's own
base (`train-sync.yaml` with that base, about 10 hours on the Mac) says how close it is to lockstep;
otherwise c is next either way.

## Steps

- [x] The user reads this plan, and `docs/JOIN-DILOCO-PLAN.md` on waldo's `join-diloco`: agreed, 2026-12-11.
- [x] The yardstick: `tools/yardstick.py`, its test, `make yardstick` (2026-12-11). `$WALDO` names
  the waldo build to run (the soak's `--waldo` one); `waldo` on the PATH by default.
- [x] The Mac fills in `data/merge-baseline/yardstick.json` (each unit's `evaluation_set_sha256`
  from code-2 round 0's merge record; ladder 463f8f9) and checks it on a baseline: the sync model
  scores 4.188 exactly (2026-12-10). Code-2 round 0's merge itself was pruned long ago; the
  baselines, kept in `~/.waldo/baseline/models`, are the check.
- [x] `rung0.py --mixed`, its tests; `make repo-tokens`; `make rung0 MIXED=6`; the gate's keys; the
  units' token check (2026-12-11). join loads the template: six units of 341 steps, 132 repos.
- [x] Plan version 2: `make pin` and `version: 2` (2026-12-11); the user signed it, runs repo 9bf643c
  (2026-12-10). code-3 ends on version 1; its roll to code-4 runs version 2.
- [x] A segment of b, then the yardstick on its rounds, beside the segment before's (the Mac,
  2026-12-12; results below). **Save each
  merge to measure by hand, before join prunes it**: copy it into the baseline's home at each roll
  (the Mac has code-3's round 3 merge, `waldo-code-3-r0002-merge-5ff6aecca5c9`, and copies its final
  merge at the roll to code-4). A missed one is lost. Fine for one experiment; a series that
  measures every segment would want the relay or a closer to score it as it goes.

## b's result (the Mac, 2026-12-12)

The yardstick, the mean over go, python, rust and typescript:

| model | loss | drop |
|---|---:|---:|
| code-3 final (round 3, language units) | 3.522 | |
| code-4 round 0 (mixed units) | 3.352 | 0.170 |
| code-4 round 1 | 3.299 | 0.053 |
| code-4 round 2 | 3.254 | 0.045 |
| code-4 round 3 (final) | 3.185 | 0.069 |
| sync baseline from code-3 final, 64M tokens | 2.997 | 0.525 |

Per language, sync then code-4 final: go 2.949 / 3.141, python 2.944 / 3.148, rust 3.119 / 3.285,
typescript 2.977 / 3.166.

- **A merge still keeps a third.** One round of join keeps 0.170 / 0.525 = 32% of lockstep's drop
  on the same 64M tokens; code-2 round 0, with language units, kept (5.356 - 4.968) / (5.356 -
  4.188) = 33%. Mixed units didn't change it. Code-4's whole segment, 256M tokens, ends at 3.185,
  short of lockstep's one round. Round 0's drop beside code-3 was a catch-up from the language
  units' dilution, not a better merge. The third belongs to merging independent runs, whatever
  the split, so c (DiLoCo's outer step) is the next lever.
- **Mixed units did shrink the wait**: the worst identity's idle went from 31% to 15%
  (plans.md, "A round waits on its slowest identity").
- **The comparison's caution:** a unit trains 341 steps of 32 sequences, the sync baseline 512
  steps of 128. Same tokens, but lockstep gets 1.5x the serial steps (waldito's rule: match
  serial steps, not tokens), and its training may include some of the yardstick's held-out
  records (about a tenth, as in merge-keeps-a-quarter.md). Both favor lockstep somewhat.
