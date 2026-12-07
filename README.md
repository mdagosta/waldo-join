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
git clone https://github.com/mdagosta/waldo-join.git ~/.waldo/join/waldo-join
~/.waldo/join/waldo-join/waldo-join https://mdagosta.com/waldo/runs/<series>
```

Leave that clone as it is: it updates itself, and only a clean `main` can. To run it by name, link
it onto your PATH, for example `ln -s ~/.waldo/join/waldo-join/waldo-join ~/bin/`.

It needs Python 3.9 or later; macOS's own `/usr/bin/python3` will do. The first time it asks for
your name in runs, an email for sign-offs and a GPU throttle. Then it signs up for the series, or,
if the series has no plan or turns it down, prints a key line to send the organizer. The provider details in its model exports
([docs/MODEL-EXPORTS.md](https://github.com/openwaldo/waldo/blob/main/docs/MODEL-EXPORTS.md)) are
the organizer's, named by each segment; until one does, waldo's example. It builds its own waldo, installs MLX, routes its pushes
through the relay for its own process only, and updates itself from this repository's main between
passes. Its log, `~/.waldo/join/logs/<identity>.log`, holds every line with a time and a source, for
you or an agent to follow. `WALDO=<path>` runs your own waldo build instead.

## Run the relay

```
./relay.py --app-id <id> --installation <number>    # key in ~/.waldo/relay/spike.pem; serves 127.0.0.1:8787
./relay.py --url /path/to/runs.git                  # no App: commits by pushing, as the tests do
./relay.py announce <series> runs/<run>             # organizer: a series' next segment, then finish <series> ends the one before
./relay.py next <series> --from <merge record>      # organizer: writes the next segment from a merge, for review
./client.py send                                    # signs a stand-in submission as alice and posts it
./client.py check <clone of the runs repo>          # re-verifies every round's records
make test                                           # races, batches and rebases against a local bare repo
```

`relay.py next` writes `runs/<run>/run.yaml`, the last segment's renamed with `base:` from a merge
the round decided, and `runs/<run>/waldo-join.yaml`: the waldo commit everyone in the segment runs (main's head
when it's written) and the prompts waldo-join answers with each round's merge. It carries over the
last segment's `mode: raw` (answer the prompts as raw continuations, not chat) and `provider:` (a
provider details file in the runs repo, by its path there). The organizer reviews them, adds
newcomers' keys, commits, pushes and announces. Size a segment's units so each round is real
compute, hours rather than minutes: the relay syncs every minute either way, and a long inner loop
between merges is what moves a model, with the gates keeping it on course. Set each stage's
`checkpoint_every` to about 15 minutes of steps, so a stop loses little; waldo-join shows the
last save's time.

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
`drop` leaves identities out; raise `version` with each change. A rolled segment's first line names
the merge it came from, and every waldo-join re-derives it before joining, so it can't be edited, and
says who it adds: `carol joined py-hello-live-8`. A segment the organizer writes, the first or by
`relay.py next` with the plan paused, they sign too:
`ssh-keygen -Y sign -f <key> -n waldo-join-series runs/<run>/run.yaml runs/<run>/waldo-join.yaml`.

`waldo-join` reaches the relay through `git-remote-relay`, beside it
([ADR 0002](docs/adr/0002-reach-the-relay-through-a-git-remote-helper.md)). The relay keeps its
clone, queue and packages in `~/.waldo/relay/state` and commits at most once a minute
(`--interval`). `GET /runs/<series>` says where a series' records and packages go and which segment
is current; `/packages/<sha256>` serves packages to anyone and takes them, signed, from a segment's
identities ([ADR 0003](docs/adr/0003-join-a-run-with-one-command.md)). `spike/run.yaml` is the
stand-in run, `runs/relay-spike-v1` in waldo-join-runs; the scripts run with
[uv](https://docs.astral.sh/uv/).
