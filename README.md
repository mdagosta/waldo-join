# waldo-join

A relay for [`waldo model join`](https://github.com/openwaldo/waldo): many people train one model,
and their signed records reach the run's repository through a GitHub App instead of a pull request
each. A community service at mdagosta.com/waldo, open source under Apache 2.0.

The relay checks each record the way join's readers do (its path, run and round, an identity from
the run file, `ssh-keygen -Y verify` in join's `waldo-join` namespace, written once) and commits it
to the runs repository as the `waldo-join` App. It can delay or drop a record but never forge one:
every reader re-verifies every signature from a plain git clone.

The App writes only runs repositories (today [mdagosta/waldo-join-runs](https://github.com/mdagosta/waldo-join-runs)),
never this one, so it can't change the relay that holds its key.

## Join a run

On an Apple Silicon Mac:

```
brew install go uv macmon
git clone https://github.com/mdagosta/waldo-join.git ~/.waldo-join/waldo-join
~/.waldo-join/waldo-join/waldo-join https://mdagosta.com/waldo/runs/<series>
```

Leave that clone as it is: it updates itself, and only a clean `main` can. To run it by name, link
it onto your PATH, for example `ln -s ~/.waldo-join/waldo-join/waldo-join ~/bin/`.

It needs Python 3.9 or later; macOS's own `/usr/bin/python3` will do. The first time it asks for
your name in runs, an email for sign-offs and a GPU throttle. Then it signs up for the series, or,
if the series has no plan or turns it down, prints a key line to send the organizer. The provider details in its model exports
([docs/MODEL-EXPORTS.md](https://github.com/openwaldo/waldo/blob/main/docs/MODEL-EXPORTS.md)) are
the organizer's, named by each segment; until one does, waldo's example. It builds its own waldo, installs MLX, routes its pushes
through the relay for its own process only, and updates itself from this repository's main between
passes. On AC power it keeps the Mac awake for as long as it runs (`caffeinate -s`), so no
`caffeinate` in front of it. On battery it pauses: training, closing, prompts and the next
segment's forecast wait, and the status line says `on battery`, until it's plugged in again. Its log, `~/.waldo-join/logs/<identity>.log`, holds every line with a time and a source, for
you or an agent to follow. `WALDO=<path>` runs your own waldo build instead.

Everything it writes goes in its home, `~/.waldo-join`, or wherever `WALDO_JOIN_HOME` names; only
waldo's shard cache, shared by the account's identities, stays in waldo's `~/.waldo/lookaside`.
Set `WALDO_JOIN_HOME` on one waldo-join's command line, never for the whole account: a second
identity on the same account runs with a `HOME` of its own, and its home follows that `HOME` only
while `WALDO_JOIN_HOME` is unset. A waldo-join that finds the old home, `~/.waldo/join`, and no
new one stops and says to move it.

## Run the relay

```
./relay.py --app-id <id> --installation <number>    # key in ~/.config/waldo-join/relay/spike.pem; serves 127.0.0.1:8787
./relay.py --url /path/to/runs.git                  # no App: commits by pushing, as the tests do
./relay.py announce <series> runs/<run>             # organizer: a series' next segment
./relay.py finish <series> runs/<run>               # organizer: ends the running segment, named, so as not to end the next
./relay.py next <series> --from <merge record>      # organizer: writes the next segment from a merge, for review
./relay.py start <series>                           # organizer: a laddered series' first segment, from its first rung
./relay.py branch <series> --from <merge record> --name <run> [--merge <step>]  # organizer: an experiment's arm
./client.py send                                    # signs a stand-in submission as alice and posts it
./client.py check <clone of the runs repo>          # re-verifies every round's records
make test                                           # races, batches and rebases against a local bare repo
```

[docs/relay-key.md](docs/relay-key.md) gives the steps to rotate the App's key.

Everything the relay prints goes to `<state>/relay.log` too (`~/.waldo-join/relay/state/relay.log`), each
line with a time, rotated at 10 MB.

`relay.py next` writes `runs/<run>/run.yaml`, the last segment's renamed with `base:` from a merge
the round decided, and `runs/<run>/waldo-join.yaml`: the waldo commit everyone in the segment runs (main's head
when it's written) and the prompts waldo-join answers with each round's merge. It copies the
tokenizer file the run file names beside it (`artifact_path`), as a rolled segment does, and carries over the
last segment's `mode: raw` (answer the prompts as raw continuations, not chat) and `provider:` (a
provider details file in the runs repo, by its path there). The organizer reviews them, adds
newcomers' keys, commits, pushes and announces.

The pinned waldo is always a commit on openwaldo/waldo main. waldo-join builds no other, so a run
file can't point contributors at other code. Some features aren't on main yet: walk once, deadline
rounds, carried optimizer state, a grown base and a Hugging Face store are in waldo's join-build,
until join-etc, join-carry and model-growth merge upstream. join refuses a run file key its waldo
doesn't know, so a segment using one can't be joined on the pinned waldo, only by machines run with
`--waldo <a join-build waldo>`, such as the organizer's own. `next`, `branch` and `start` read the
pinned commit's `internal/join/plan.go` and warn, naming each such key.

With `store: huggingface` (join-build), each identity publishes its packages to its own Hugging Face
account, named as `hf:` beside its key, and fetches the others' from theirs. The relay then carries
only the signed records, none of the packages: waldo-join uploads and downloads only within a
`file://` store. A roll keeps each identity's `hf:`. A join request doesn't carry an account yet,
so in such a series newcomers wait, and the organizer adds them by hand. For the same reason
`relay.py start` won't write a Hugging Face rung's first segment, a ladder won't climb into one while
an identity has no `hf:` (the relay says who), and `branch --grown` takes only a `file://` store's
package.

A segment that walks once (`walk: once`, waldo's join-build) reads its units' data in one order by
the corpora in its `pins:` file. The relay won't announce one without that file, which `waldo model
join-pin <run.yaml>` writes, nor climb into a rung whose plan doesn't pin it. `next` and a roll copy
it. They drop any segment's `seed:`, walking once or not: join's walk starts again in a new run, so
the next segment takes its own seed, a fresh order. `relay.py branch` keeps `seed:`, which arms
compare by.

`relay.py branch` writes an experiment's arm the same way, from the last decided merge of any
segment, a laddered series' too, into another series (not a laddered one), under the name given.
`--merge '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}'` sets join's merge
step (add `across_segments: true` to carry the base's momentum into the arm's first round, to
continue a DiLoCo arm); without it the arm takes the plain mean, or keeps the step its segment had. `--rounds '{pretrain:
8, tokens_per_round: 5570560}'` sets its pretraining rounds over the segment's (here half-length rounds,
170 steps each, twice as many). Arms branched from
one merge start from one model and differ only in how they merge. Announce them into one series and
they run one after another.

`--grown <store>/<run>/<identity>/<model>` starts the arm from a grown model instead: a deeper copy of
the merge, which `waldo model compose` makes with `base.grow`. Put its package in an identity's store
for a running segment, as `<store>/<run>/<identity>/<model>/`. That identity's waldo-join uploads it,
and branch refuses until every file is on the relay. The arm's `base:` pins every file, and join takes
the grown model's architecture from it, so the run file's `architecture:` stays as it was. Every
identity in the arm needs a waldo that knows growth: until growth is in waldo main, only machines run
with `--waldo <a join-build waldo>` can join it.

Once a segment's rounds begin, its run file and the files beside it stay as they are (its
`waldo-join.yaml` may change): join would take an edit as a new run from round 0, so the relay takes no more of its records and won't roll it, and
waldo-join won't join it; start a new segment instead. A series with no plan (an arm, a
fine-tuning run) finishes its segment by its rounds once the segment after it is announced, with
no `finish` needed; with nothing after it, it stays open, and its joiners wait. After a finished
segment with nothing announced, waldo-join waits for the next too, as it does between segments. Once every series a segment is in has
finished it, the relay writes `ended.yaml` beside its run file, and join prunes all of it but the
merge the next one starts from. Size a segment's units so each round is real
compute, hours rather than minutes: the relay syncs every minute either way, and a long inner loop
between merges is what moves a model, with the gates keeping it on course. waldo-join has waldo
save at least every 15 minutes (`training.checkpoint-minutes`), however slowly the steps come, so
a stop loses little; a status line ends with "saved" after each save. While a unit trains, its status
line reads what, where, then when: `training python code-2 round 4/4  41% ETA 1h 32m`, rounds
counted from 1 of the segment's total, and the ETA from the steps since the unit started or resumed
over the time they took. The heat beside it takes the thermostat's color for what it does next:
cyan below 38C (the throttle climbs fast), green to 50C (slowly), yellow to 55C (it steps down),
red past 55C or with a fan (it halves).

A series can roll itself instead ([ADR 0004](docs/adr/0004-segments-roll-themselves.md)). The
organizer pushes `series/<series>.yaml`, JSON signed with their own key
(`ssh-keygen -Y sign -n waldo-join-series`), beside it as `.yaml.sig`:

```
{"kind": "waldo-join-series", "schema": 1, "series": "<series>", "version": 1, "organizer": "ssh-ed25519 AAAA...",
 "early": 2, "admit": "anyone", "waldo": "main", "prompts": ["def hello():"], "mode": "raw"}
```

Newcomers' waldo-join then signs them up with a signed request, and the relay, once a segment's last
round is decided, writes and announces the next one with them in it; a newcomer can end a segment
early, once it has run `early` rounds. `admit` can list keys instead, `paused: true` stops it, and
`drop` leaves identities out; raise `version` with each change. `own` lists the organizer's own
identities' keys: a segment with anyone else in it runs `replicas: 2` (or more, if its source does),
so an outsider's units have a replica to agree with; otherwise replicas are the source's, the rung's
template or the last segment (ADR 0004). A rolled segment's first line names the merge it came from, and every waldo-join re-derives it before joining, so it can't be edited, and
says who it adds: `carol joined py-hello-live-8`. A segment the organizer writes, the first or by
`relay.py next` with the plan paused (never in a laddered series, which the relay rolls), they sign
too, every file in it: `ssh-keygen -Y sign -f <key> -n waldo-join-series runs/<run>/run.yaml
runs/<run>/waldo-join.yaml`, and any other.

A series can climb a ladder ([ADR 0006](docs/adr/0006-a-series-climbs-a-ladder.md)). The plan's
`ladder` lists rungs, each a template run file under `series/<series>/<rung>/` (no name, base or
identities, and a gate after a stage it has rounds for), the files a segment needs beside it, both
pinned by sha256, and a budget of decided rounds:

```
"ladder": [{"rung": "base-20m", "template": {"path": "series/code/base-20m/run.yaml", "sha256": "..."},
            "files": {"tokenizer.json": "..."}, "rounds": 200}]
```

`relay.py start <series>` writes the first segment from the first rung, with the identities whose
join requests are in (and any `--identity name=key.pub`); the organizer signs every file in it.
From there the relay rolls by the gate: passed, the next rung from the passing merge; not passed, or
ended early, the same rung again, its rounds added to `spent:` in `waldo-join.yaml`; its budget spent,
it waits for a new plan version; the last rung passed, the series is done. Readers re-derive each
roll, its rung's files included, and join nothing else beside it.

A rung can count tokens instead (PROTOCOL 4: run the relay on it before signing such a plan). A
rung's tokens are what its decided rounds' merges accepted: each listed unit's `tokens_per_round`,
once per unit.
- `"gate_tokens": 268173312` checks its gate at the end of a stage scheduled to bring the rung to
  that many tokens at full pace. The relay writes each segment's gated stage as the rounds left to
  get there, so early ends carry the count (`trained:` in `waldo-join.yaml`) and the gate still
  comes. Units a merge leaves out make the check come short of it (ADR 0006).
- `"budget_tokens"` in place of `"rounds"` makes the budget tokens too (`spent_tokens:`, and
  `spent_in: tokens` on the relay's page).

Such a rung's template needs `units`, a `tokens_per_round` in `rounds`, rounds only in the stage
its gate follows, and plain whole numbers in `rounds`.

The code series' plan and its first rung are staged here, laid out as in the runs repo:
`series/code.yaml` and `series/code/base-20m/`. `make rung0` writes that rung's units and file
filter from code/permissive's manifest (`INDEX=` the waldo-index checkout); `make pin PLAN=<runs
repo>/series/code.yaml` pins a plan's rungs to their files before it's signed.

`waldo-join` reaches the relay through `git-remote-relay`, beside it
([ADR 0002](docs/adr/0002-reach-the-relay-through-a-git-remote-helper.md)). The relay keeps its
clone, queue and packages in `~/.waldo-join/relay/state` and commits at most once a minute
(`--interval`). `GET /runs/<series>` says where a series' records and packages go and which segment
is current; `/packages/<sha256>` serves packages to anyone and takes them, signed, from a segment's
identities ([ADR 0003](docs/adr/0003-join-a-run-with-one-command.md)). `spike/run.yaml` is the
stand-in run, `runs/relay-spike-v1` in waldo-join-runs; the scripts run with
[uv](https://docs.astral.sh/uv/).
