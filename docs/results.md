# Results: what each experiment was, what it scored, what it took

The runs repo already keeps every run's records: run files, claims, submissions and merges, with
each unit's losses, what was accepted or dropped, and every timestamp and hash. Two more kinds of
file go beside them, so one clone answers "how did coding-3 compare to grow-16-1?" with no other
context: a score file per scored model, and an experiment file per question tried. `tools/ledger.py`
joins the three. Weights, logs and run BOMs stay out.

```
runs/<run>/...                 records, as the relay commits them
scores/<run>/<model>.json      a model's scores (a hand experiment's: scores/<experiment>/)
experiments/<name>.yaml        what was tried, against what, and what came of it
```

Scores stay out of `runs/<run>/`: once a segment's rounds begin, any other file there is an edit,
and the relay and waldo-join stop taking the segment.

## The score file

```json
{
  "kind": "waldo-join-score",
  "schema": 1,
  "model": "waldo-carry-m-1-r0003-merge-4d3d3341c845",
  "model_sha256": "…",
  "run": "carry-m-1",
  "round": 3,
  "scorer": "yardstick",
  "records": {"go": "…", "python": "…", "rust": "…", "typescript": "…"},
  "waldo": "waldo-309e62d…",
  "losses": {"go": 2.81, "python": 2.77, "rust": 2.90, "typescript": 2.79},
  "mean": 2.818,
  "scored_at": "2026-12-27T19:00:00Z",
  "source": "measured"
}
```

(The losses here are made up, to show the form.)

- `model_sha256`: the weights scored, `weights_sha256` from waldo's answer, which is a merge
  record's `model_sha256` for a merge. Null if waldo didn't say.
- `run` and `round`: read from a merge's name, `waldo-<run>-r<round>-merge-<hash>`, or given. A
  model that's no round's merge (a grown base, a unit alone) has `round: null`. A hand
  experiment's model has `run: null` and `experiment: <name>`.
- `scorer` and `records`: what scored it. For the yardstick, the hashes of the held-out records
  each probe scores (data/merge-baseline/yardstick.json), which every answer was checked against.
  Only `yardstick` scores compare with each other. The others so far: `yardstick-64` (its probes
  cut to 64 records, about 0.10 higher), `yardstick-go` (its go probe alone), `go-64`,
  `own-round-records` and `own-unit-records` (held-out loss on a round's or a unit's own records,
  from before the yardstick), `code-programs-124` and `code-programs-v2-105` (programs that run,
  out of the prompts), and `waldito-321`/`waldito-334`. `scorer_note` says more where the short
  name doesn't.
- `waldo`: the name of the waldo binary that scored it. waldo-join names the ones it builds
  `waldo-<commit>`.
- `losses` and `mean`: each language's held-out loss and their mean, unrounded. A score of one
  language (`yardstick-go`, `go-64`, `own-unit-records`) has its loss in `losses` and no `mean`. An
  eval that counts answers instead has `passes` and `total` in their place.
- `source`: `measured` when a tool wrote it as it scored, or for a score backfilled from prose,
  `<file>@<commit>` it was read from, with the sentence itself as `quote` (and `losses_source` for
  per-language losses quoted elsewhere). A score the prose gives only as a mean has `mean` alone.
- Backfilled scores may also have `note` (a judgment the backfill made, such as which merge a
  segment's score belongs to), `named_by_backfill` (a hand model the prose didn't name),
  `unit_of` (a unit scored alone), and `passes_by_language`/`total_by_language`.

`tools/yardstick.py <model> --record <runs clone>` (`make yardstick MODEL=<model> RECORD=<runs
clone>`) writes one as it scores, after printing the scores as before. `--run` and `--round`
(`RUN=`, `ROUND=`) name them for a model whose name doesn't. A hand model, on no run, is recorded
for its experiment instead: `--experiment <name>` writes `scores/<experiment>/<model>.json`, with
`run: null`. It refuses, before scoring, a model it can't place or a run not in the clone. The
organizer commits the file to the runs repo.

## The experiment file

One per question, in words a reader with no other context can follow. Each is a small experiment,
in the shape of a topic's plan and status (dotfiles' docs/status.md, "A topic is an experiment"):
the hypothesis, null and prediction are committed before its arms start, and aren't edited after;
the result and verdict are added once measured.

```yaml
kind: waldo-join-experiment
schema: 1
name: growth
question: Does growing a merged model deeper (8 to 16 layers) train better per hour than keeping it?
hypothesis: grown to 16 layers, a merged model reaches a lower score in the same clock hours
null: the 16-layer arm scores within noise of the 8-layer one at the same hours
prediction: grow-16-1's round-1 yardstick at least 0.03 below grow-8-1's; refuted if not
baseline: grow-8-1
arms:
  - run: grow-16-1
    differs: carry-m-1's final merge grown to 16 layers (31.5M), its new blocks starting at zero
same: 2 rounds, six mixed units, seed grow-16-1, carry_optimizer merged, waldo-309e62d
started: 2026-12-27
result:                          # once measured: the measurement alone, and how it was taken
verdict:                         # then supported, refuted or inconclusive, against the prediction
decision: open                   # adopted, dropped, or open
write_up: plans.md, "A growth run"
```

- **Registration.** The ledger reads the runs repo's history. What an experiment pins is its
  hypothesis, null and prediction, and its design: `baseline` (or `baseline_model`),
  `baseline_note`, `same`, and each arm with its `differs`. It's registered if those have read as they do now since a commit
  that comes before each arm's first claim in the history (an ancestor of the commit that added
  it: the relay commits every claim, so the order can't be dated after the fact). It's post hoc if
  that commit came after, including an edit after the first claim, even one reverted since. So
  commit and push an experiment before its arms start; a pull that rebases it onto the relay's
  newer records puts it after them. Commit dates are shown, not trusted. Renames are followed; a
  file deleted and written again starts over. With no hypothesis it's unregistered; not yet
  committed as it reads, it's "not committed"; with no arm whose run is in `runs/` (a hand
  experiment), or a shallow clone, it can't be checked. An arm whose run has no claim yet doesn't
  count against it.
- **Amendments.** A change to a stated field after the arms start is a new line in that field,
  marked `(post hoc, <date>)` (either case, anywhere in the line); the original stays and stays
  credited: the ledger matches the unmarked lines and shows "amended post hoc since". A field's
  lines are a list's items or a block's lines, so either form reads. A field all of whose lines
  are marked, such as a prediction added after the results, makes the experiment post hoc. A key
  beside the field (`prediction_post_hoc:`) isn't read: the file is a row saying so.
  ```yaml
  prediction:
    - grow-16-1's round-1 yardstick at least 0.03 below grow-8-1's; refuted if not
    - by round 2, if not round 1 (post hoc, 2027-01-02)
  ```
- **One change an arm.** `differs` names the one thing the arm changes from the baseline; an arm
  that changed several lists them, `differs: [a, b]`, and the ledger marks it, since its result
  can't say which change did it.
- **The verdict** is its first word, one of supported, refuted or inconclusive (`Supported.` and
  `refuted, by 0.01` read too: the rest is its note), and needs a prediction to be judged against;
  anything else is a row saying why. `decision` is separate: what was done about it.
- **`null`**, written as a key, is YAML's null; the ledger reads it as the field `null`.

- `baseline` and each arm's `run` name runs in `runs/` (`baseline_note` says which round, if it
  matters). An arm of a hand experiment names a
  `model` instead, scored under `scores/<experiment>/`, and gives the times its write-up has as
  `clock_hours` and `unit_hours`, since it has no records to count them from. A hand model as the
  baseline is `baseline_model`; `--against` compares runs only. An arm of several models none of
  which is scored alone here (an average of three subsets, units scored one by one, a merge planned
  and never made) is a `group`, a name for it, with `differs` saying what's in it.
- Every run belongs to at least one experiment. The main line (code-1 on, coding-1 on) is one, so
  no run is left unexplained; the ledger says "in no experiment" for one that isn't in any.

## The ledger

`tools/ledger.py <runs clone>` (`make ledger RUNS=<clone>`): each experiment, then one row per run
and decided round, decided as join decides it, with:

- its stage, tokens (the accepted units'), units accepted and dropped;
- its clock: the round's first claim to its decision (the quorum's last agreeing merge);
- its unit-hours: each submission's time from its claim, by identity. That's wall time on that
  machine, waits included (the thermostat, downloads), and it counts work that was dropped, such as
  a unit a deadline's membership left out: the compute spent, not only the compute kept;
- the units' mean start and merged held-out loss, from the merge's evidence, and the round's
  yardstick score; scores by other measures are listed beside it in `--json`.

Each run's line after its rounds totals them, with the unit-hours by identity. A run without its
run file, or with no round decided yet, is a row saying so. A score file that isn't schema 1's
shape (a mean that isn't a number, losses not by language, another schema) is listed as not read,
and why; so is a hand model's score that names no `experiment`, and two yardstick scores for one
model, since which is right isn't known, unless just one is `measured`: it supersedes the others,
listed as superseded. An experiment
file that isn't a mapping, or whose arms, runs or models aren't names, is a row saying why. A record
time with no zone is unknown, and a field of the wrong type counts as missing.

- `--best`: every model with a yardstick score, best first, with its experiments and what it took from
  scratch: tokens, clock and unit-hours summed back through the merges its base came from, to the
  first base that's no decided round's merge (the `from` column; `init` for random weights). A hand
  experiment's model has its experiment file's times; a score on no decided round's merge (a grown
  base) is `no round`, its times unknown.
- `--against <arm>`: the arm beside its baseline round by round: each side's score, how far the
  arm is ahead (how much lower its score is), and each side's clock and unit-hours, then their
  totals. The baseline is the one the experiment naming it an arm gives, or `--baseline <run>`.
- `--csv`: one row per decided round, for a spreadsheet (with `--best`, one per ranked model).
  `--json`: everything, per unit too (with `--best`, `{"best": <the ranking>, "unread_scores":
  {<path>: <why>}}`). The text, with `--best` as without it, ends with the scores not read.

Records are read as the relay committed them, which checked each one's signature.
