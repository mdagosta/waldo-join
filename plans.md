# Plans

## main
The roadmap. waldo-join trains one model with many people through a relay. The goal is about 500
contributors of mixed speed, slow computers counting, in one series. Rung 0 of the training ladder
(a 20M code base, docs/ladder.md) runs on alice, bob and carol on the Mac, and the methods for
merging many contributors are measured on it. What was built or measured is in docs/ (ladder.md,
pruning.md, experiments/); this file keeps what's still open.

The order (the user, 2026-12-12, changed 2026-12-20): still experimenting, on `--waldo` builds. A
status update in the openwaldo Slack comes first. Production waits on the epiphyte incubator:
finish building it and port its apps, then the relay in epiphyte. But waldo's join work goes
upstream now, as one PR (below), not after the relay runs reliably.

### Next: one upstream PR from join-utils (the work is in waldo)

The user, 2026-12-20: get join-utils to waldo upstream as a PR soon, with join-diloco's DiLoCo work
in it. One PR, not two: gmk is busy, and one big PR is easier for him to review than two small
ones. join-utils is already merged into join-diloco (52cc1c8 has 43bc94a, the prune fix), so
join-utils may just fast-forward to join-diloco.

- [ ] waldo (its plan in waldo's plans.md, `## join-utils`, worked in waldo dev): bring
  join-diloco into join-utils (`git merge-base --is-ancestor join-utils join-diloco`, then
  `git merge --ff-only join-diloco` on join-utils), merge waldo's main in, run the tests and
  /vet-changes, fix the real findings, and write the PR description in join-utils' status section:
  what join adds, the prune fix, and the DiLoCo merge method (`diloco-nesterov-f32-v1`, momentum
  0.9, learning rate 0.7) with the experiments so far (diloco-1's merges 3.129, 3.067, 2.995, 2.904
  on the yardstick, code-5's plain mean 3.139, 3.109, 3.060, 3.012).
- [ ] The Mac: /container-sync join-utils out of waldo dev, review it, push it to GitHub and open
  the PR to waldo upstream.

### The prune leak (done; the fix is in waldo)

join prunes each round of a segment once a later merge is agreed, and the segment before once the
next starts from it (docs/pruning.md). It never prunes an ended segment whole. The day's soak, `du`
2026-12-15 22:43 to 2026-12-16 21:49 (`~/.waldo/join/code-1-du.txt`), over code-6's rounds 2-4 and
the roll to code-7: the store (+0.14 GB), the relay's `packages/` (-0.97 GB) and the shared cache
stayed flat, and join pruned code-6's earlier rounds (2.6-2.9 GB each). But each identity's
`models/` grew 0.8-0.9 GB and `work/` 0.16 GB. alice's `models/` still held code-3's final round
(since about 2026-12-11), code-4's and code-5's last two rounds, and code-6's and diloco-1's final
rounds, each a merge and six units (about 1 GB). Her `work/` held code-5's, code-6's and diloco-1's
exports and fetched files (1.3-2.5 GB each). Every one of those segments has the relay's
`ended.yaml`, in the runs repo and in alice's `waldo-join-runs/`.

The cause, in join-utils' `internal/join/prune.go`: `prune()` looks only at `previous`, the run the
current plan's base came from. Segments two or more back are never looked at again.

- [x] waldo (join-utils, then merged into join-diloco; its plan in waldo's plans.md, worked in waldo
  dev): each pass prunes every ended segment (its rounds, exports and fetched files), keeping only
  a merge that a live segment's plan names as its base. No separate cleanup: the first pass on the
  fix clears what's there now (about 6 GB of `models/` and 4-5 GB of `work/` per identity).
  Done: join-utils 43bc94a, merged into join-diloco 52cc1c8.
- [x] The Mac: build `--waldo` from the fixed branch; restart alice, bob and carol on it.
  Done 2026-12-16: `~/.waldo/join/bin/waldo-52cc1c8`. Its first pass freed 10-17 GB per identity.
- [x] Checked live: `du` before and after a segment roll, with no ended segment left in any
  identity's `models/` or `work/`. Done 2026-12-18, at the roll from coding-1 to coding-2
  (`relay.py finish coding`): each identity pruned coding-1 (5.1-9.0 GB) and came back to models
  5.9 GB and work 1.9 GB (from 7.9-9.8 and 4.2-4.5), within 0.3 GB of the 2026-12-16 level; the
  store went from 4.6 to 1.9 GB and the relay's packages from 7.1 to 4.9 GB. What's left is
  coding-2's base (code-4's final merge) and two segments the relay never ended, so join keeps them
  rightly: code-7 (stopped by hand; code-6's merge copy, its base, and a unit) and diloco-1 (its
  series' last segment; its round 3). `relay.py finish code` and `finish diloco` would end them.

### Merging at 500: the experiments on the code series

The code series is an experiment now, not a clean base, and spending GPU to measure the methods is
fine (the user, 2026-12-12), without wasting electricity. What's measured so far
(docs/experiments/):
- **One round keeps about a third of lockstep's drop** on the same tokens, with language units
  (33%) and mixed units (32%) alike (merge-keeps-a-quarter.md, mixed-units.md).
- **Mixed units cut idle time:** the worst identity's idle went from 31% to 15%.
- **DiLoCo's outer step beats the plain mean:** diloco-1 went 3.185 to 2.904 in four rounds, its
  drops growing; code-5, the plain mean from the same start, went to 3.012: 0.108 behind, ten times
  the seed noise (outer-step-experiment.md).
- **A unit alone scores worse than its base** (3.28-3.33 against 3.185) and the mean beats every
  unit. `make drift` says that's the restart, not drift.
- **Many slices** (many-slices.md, slices-results.md): mixed slices merge well, with diminishing
  returns (3.153, 3.135, 3.130 at 4, 8, 12); balanced language-heavy slices don't get back to the
  base (3.210 at 12). Decided (dealing-at-500.md): deal each unit a mixed share, weight by tokens,
  no shares or second level of closers yet.
- **Closing's cost is scoring**, 2-6 minutes a unit; a pass is about 0.31 s a record plus 14 s fixed,
  so one process for many passes would save little.

Merges to measure are copied by hand into `~/.waldo/baseline/models` before join prunes them;
`make yardstick MODEL=<merge>` scores them against data/merge-baseline.

- [ ] diloco-2 (arm C): B's merge, with `learning_rate: 0.0003` set by hand in its run file
  (`relay.py branch`, reviewed before it starts); stopped after round 0 unless its merge scores
  3.119 or lower (outer-step-experiment.md, "Arm C as decided again"). Compare its closing minutes
  with code-5's 2-6 a unit.
- [x] The 64-record check, when the GPU is idle: score code-5's and diloco-1's round merges at 64
  records and compare their gaps with the 256-record ones. If the order and the gaps hold, to
  within the 0.01 seed noise, closers can score 64 records, and a unit closes in about a third of
  the time (dealing-at-500.md).
  Done 2026-12-17, on waldo-52cc1c8 (`~/.waldo/baseline/score64/`: score.py, results.tsv). The
  256-record passes reproduce the recorded means exactly, on the yardstick's own records (32 of
  32 hashes). Means of the four probes:

  | merge | r0 256 | r0 64 | r1 256 | r1 64 | r2 256 | r2 64 | r3 256 | r3 64 |
  |---|---|---|---|---|---|---|---|---|
  | code-5 | 3.139 | 3.241 | 3.109 | 3.217 | 3.060 | 3.169 | 3.012 | 3.118 |
  | diloco-1 | 3.129 | 3.240 | 3.067 | 3.166 | 2.995 | 3.092 | 2.904 | 3.003 |

  - 64 records score about 0.10 higher on every merge (+0.097 to +0.112): a harder subset, so a
    64-record score never compares with a 256-record one, and stop rules (3.119) stay in 256 terms.
  - diloco-1 minus code-5, by round, at 256 and 64: r0 -0.010, -0.001; r1 -0.042, -0.051; r2
    -0.065, -0.077; r3 -0.108, -0.115. Every gap outside the noise keeps its sign; the most a gap
    moves is 0.012 (r2), just over the 0.01 noise.
  - One pair of the 28 swaps order: code-5 r2 and diloco-1 r1, 0.007 apart at 256 and 0.003 the
    other way at 64, both inside the noise.
  - A pass takes 16 s at 64 records against 55 s at 256: a unit closes in about 0.3 of the time.
  - So 64 records rank merges as 256 do, up to the noise, with gaps moving by up to about 0.01.
- [ ] If diloco-2's lower inner lr wins, try it on the language pool, to see whether skewed units
  then merge closer to mixed ones (many-slices.md).
- [ ] The matched lockstep baseline from code-4's final merge (a sync run at 341 steps of 192
  sequences, leaving out the yardstick's held-out records), when the GPU has a gap: drops compare
  only at one starting loss, and the first baseline started from code-3's (outer-step-experiment.md,
  "3. Lockstep at a unit's serial steps").

### No training on battery

On 2026-12-17 alice trained on battery for about 50 minutes: `power()` (waldo-join) reads `pmset -g
batt` each minute but only warns once, and training carried on. Running a battery down on training
isn't worth it.

- [ ] **battery-pause**: on battery, pause all model building, and say so (`## battery-pause`).

### Read-only checks as one script

The Mac's Claude runs the same checks again and again as fresh pipelines (grep, cut, head), each
one a permission prompt the user has to read. As one read-only script, it can be allowed once.

- [ ] **look**: `tools/look.sh` and its Makefile targets (`## look`).

### A round waits on its slowest identity

On code-3, alice and bob waited hours on carol's last unit (throttle 0.02, ETA 7h). The test for any
answer is the user's goal: at 500 joiners of mixed speed, the slowest never stalls everyone and a
slow machine's work always counts. At 500 some joiner is always slow, so the tail has to be
designed for. Measured with `make idle` (tools/idle.py): language units idled 4-31% each; mixed
units (code-4) 1-15%.

The options:
- **Backup copies**, as MapReduce does: an idle identity trains a copy of the slowest unit, and the
  first to finish counts. But it spends a fast machine on work already being done, and when the
  fast copy wins, the slow machine's work doesn't count.
- **Size the work to the identity:** `waldo model forecast` measures each identity's speed at
  preflight; a slow identity claims a unit with fewer tokens, and the merge weighs units by tokens.
  Everyone counts, but forecasts swing with the throttle, so it wants re-forecasting or slack.
- **Tiers by speed:** units cut to a tier's pace, claimed within the tier; less exposed to a bad
  forecast.
- **A late unit counts in the next round:** the round closes on a deadline or a share of its units,
  and a late unit merges into the next, weighted down for its older base, as asynchronous local-SGD
  does. Nobody waits, but the merge rule changes and every closer must agree on which late units a
  round takes.

- [ ] Pick one with the user, by the 500-joiner test.

### The ladder past rung 0

- [ ] Rung 0's gate (held-out loss at most 0.5) can't pass: code-6's units ended at 2.72-3.17, so the
  series rolls code-N forever, and a climb to the next rung has run only in tests. Set a gate it can
  reach in the series plan (a plan setting, not a code bug), and watch the first climb live.
- [ ] Plan version 2 (gate, provider, replicas), when the series opens to people besides alice, bob
  and carol (docs/ladder.md, "Plan version 2, for later"); series/code/provider.json is staged.
- [ ] Corpora have to reach contributors before the relay goes public: rung 0 reads code/permissive
  through each identity's index, which works because all three are on one Mac.
- Later rungs (the ladder's design, 2026-12-06): grow the base (`waldo model grow`, waldo's
  model-growth branch, once join accepts a grown base) and keep pretraining; fine-tuning per
  language, gated by executable checks like `evaluate_python.py`; maybe per-language branches from
  the base, or an MoE once waldo has one.

### Production: the relay in epiphyte

`relay.py` runs as its own script: a `ThreadingHTTPServer`, a sqlite file and a local clone of the
runs repo. In production it moves into epiphyte, which already has the deploys, logs and upkeep,
and its sqlite goes to the DigitalOcean managed Postgres, whose backups cover it. One relay on one
machine stays the design: it commits through its own clone. The join protocol doesn't change, and
the standalone relay stays, on sqlite by default, for anyone trying it from a fresh clone.

What it keeps today:
- **sqlite** (`<state>/queue.sqlite`, `Relay`): `queue`, signed records accepted (201) but not yet
  committed, the one table whose loss loses work; `segments`, a row per segment; `series`, a row
  per series (the organizer's key, the highest plan version seen).
- **The runs repo clone** (`<state>`): every commit and roll goes through it; it can be cloned again
  from GitHub.
- **Packages** (`<state>/packages`): uploads up to 2 GiB each, by sha256.
- **The GitHub App key** (`--key`): a secret, in epiphyte's own secret store.

The shape: `Relay` already holds the logic, apart from `Handler`, which only routes.
1. sqlite stays the default; `--database postgresql://...` picks Postgres. `Relay` takes a
   connection, and the queries that differ get one version per database (`INSERT OR REPLACE`
   against `ON CONFLICT ... DO UPDATE`, `PRAGMA table_info` against a migration, `ORDER BY rowid`
   against a serial `id`). The tests run on both.
2. The `threading.Lock` stays for one process; with several, a Postgres advisory lock around the
   batch commit and a roll.
3. epiphyte's handlers for `GET /runs/...`, `GET /packages/<sha256>`, `POST /records`, `/requests`
   and `/packages/<sha256>`, calling `Relay` as `Handler` does; git and GitHub calls go to a thread
   pool, and `Relay.run`, the batch loop, becomes a periodic task.
4. The organizer's commands (`announce`, `start`, `next`, `finish`) run against the same database.

- [ ] relay.py: `Relay` takes a connection; tests pass on sqlite as they do now.
- [ ] Postgres beside it (`--database`), and the same tests against a local Postgres (a container on
  Colima).
- [ ] How epiphyte takes the code: import waldo-join's relay at a pinned commit, not a copy, so a fix
  lands in both. relay.py is a uv script (`pyjwt`, `pyyaml`), so it may need to become a module
  (`relay/` with `__init__.py`), with the script a thin wrapper.
- [ ] epiphyte's handlers and the periodic task; tests/test_endpoints.py run against it.
- [ ] A health endpoint (the relay already writes `<state>/relay.log`).
- [ ] Packages: a volume on the machine, or DigitalOcean Spaces, which backs them up and lets
  `GET /packages` redirect rather than stream 2 GiB through epiphyte.
- [ ] Move a series off the sqlite relay: drain the queue (a batch commit with nothing left), copy
  `segments` and `series` into Postgres, point joiners at the new URL.

### Parked: split code/stack-v2-edu into a manifest per shard

Parked 2026-12-07, not started; rung 0 went ahead on code/permissive without it.
`code/stack-v2-edu` is one manifest of 246 shards, 67.8 GB, and waldo pins and fetches every shard
of a manifest it's given, so nothing smaller than all of it can be named. The idea: language
directories, one manifest per shard (`code/stack-v2-edu/python/stack-v2-edu-python-0001.yaml`), so
`code/stack-v2-edu` still means all of it, `.../python` all Python, and one file one shard of
about 275 MB. Saved BOMs don't change. Each manifest needs what `index/verify.go` checks: `name`
equal to its filename, `licenses` the sorted union of its shards', its one language, assessment and
redaction totals summed over its shards, and the rest of the header copied. Language per shard
comes from data/stack-v2-edu-shards-by-language.tsv, numbered in manifest order.

- [ ] Before doing it: the index is gmk's (only he has committed under `code/stack-v2-edu`), so its
  layout upstream is his call, and a re-ingest would rebuild the single manifest unless `waldo
  index ingest` learns to split by input file. Until then the same script (about 100 lines, a
  Makefile target, then `waldo index verify`) can write the split into a local index.

### From waldo's TODO.md

waldo's Mac Claude will send waldo-join's items from waldo's TODO.md (moving to waldo's plans.md on
md/waldito); they go here, then into the parts above.

## battery-pause

On battery, waldo-join pauses all model building, and on AC it carries on where it was. Training
on battery isn't worth wearing out the battery (the user, 2026-12-17). Today `power()` (waldo-join)
reads `pmset -g batt` each minute, from the thermostat and at startup, warns once, and training
carries on; tests/test_waldo_join.py has a test of that warning.

### Requirements

- **Everything that builds a model pauses:** training, closing (scoring merges), and anything else
  that runs waldo on the CPU or GPU. Network work (fetching records, shards, packages) can go on.
- **Training** pauses by holding `gpu.throttle` at 0 (waldo waits between steps; the thermostat's
  comment on a level of 0). The thermostat doesn't step while paused. Back on AC, the throttle goes
  back to the level it had, and the thermostat carries on from there.
- **Closing and the rest** wait before they start while on battery. One already running may finish
  or pause, whichever is simpler; say which in the code.
- **The warning**, when the power goes to battery, is just `on battery power: training paused`, in
  the warning's yellow, once per change. Back on AC, one line saying training resumed.
- **The status line** shows `on battery` as a field, the way it shows `saved`, in the warning's
  yellow, in place of the ETA, which would mislead while paused.
- **Keep what can be kept:** a paused unit keeps its checkpoints and resumes from them. A claim may
  lapse after `claim_minutes` (480, 8 hours) and go to another identity's computer; that's accepted.
- **Off macOS** nothing changes.

### Steps

- [ ] **Tests first:** extend the battery test so it fails today: on battery, the throttle is set
  to 0 and the warning is the new one; on AC again, the old level comes back; the thermostat
  doesn't step while paused; a close doesn't start while paused.
- [ ] **Pause training** in `power()` and `step()`.
- [ ] **Hold closing** and anything else that runs waldo while on battery.
- [ ] **The status line's field** and the two warnings.
- [ ] **On the Mac** (after /merge): unplug for a few minutes while the three train, and see each
  pause and resume.

## look

`tools/look.sh`: the read-only checks the Mac's Claude runs again and again, as one script that can
be allowed once, so the user stops reading a new pipeline at every prompt. It runs on the Mac (pmset,
`hc`, the identities' homes); in the container, tests stub those.

### Requirements

- **Changes nothing:** reads and prints only. The one exception is `du`, which appends its reading
  to a file under `~/.waldo/join/`.
- **Each subcommand has a Makefile target of the same name**, so `make tabs`, `make sleeps` and so on.
- **Subcommands:**
  - `tabs`: the last two non-blank lines of the alice, bob and carol tabs (`hc read <tab>`), and the
    relay log's latest lines (`~/.waldo/relay/state/relay.log`).
  - `sleeps [HH:MM]`: sleep, wake and AC/battery changes from `pmset -g log` since a time (today's
    midnight by default), then who holds sleep off now (`pmset -g assertions`).
  - `du`: each identity's models/, work/ and store sizes, appended to `~/.waldo/join/code-1-du.txt`
    with the time, in the format already there, and printed.
  - `heads FILE`: a file's markdown headings, with line numbers.
- **Plain bash 3.2** (macOS's), no heredocs inside `$(...)`.

### Open question

- How `tabs` finds the tabs: Herdr's tab ids (t2g, t2h, t2j today) change when a space is rebuilt.
  By name, if `hc` can look one up; otherwise from a line in `~/.waldo/join/` the Mac keeps.

### Steps

- [ ] **Tests first**, with pmset, hc and the homes stubbed: each subcommand's output on a fixed
  input, and that nothing but `du`'s file is written.
- [ ] **`tools/look.sh`** and the four Makefile targets.
- [ ] **On the Mac** (after /merge): each target once against the running three; then the user
  allows `tools/look.sh` in the settings.
