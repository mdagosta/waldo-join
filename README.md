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

## Use

```
./relay.py --app-id <id> --installation <number>    # key in ~/.waldo/relay/spike.pem; serves 127.0.0.1:8787
./relay.py --url /path/to/runs.git                  # no App: commits by pushing, as the tests do
./relay.py announce <series> runs/<run>             # organizer: a series' next segment, then finish <series> ends the one before
./waldo-join http://127.0.0.1:8787/runs/<series>    # contributor: set up, then join the series' segments
./client.py send                                    # signs a stand-in submission as alice and posts it
./client.py check <clone of the runs repo>          # re-verifies every record
make test                                           # races, batches and rebases against a local bare repo
```

A contributor puts `git-remote-relay` on their `PATH` and sends pushes to the runs repository
through the relay ([ADR 0002](docs/adr/0002-reach-the-relay-through-a-git-remote-helper.md)):

```
git config --global url."relay::http://127.0.0.1:8787/".pushInsteadOf https://github.com/mdagosta/waldo-join-runs
```

The relay keeps its clone, queue and packages in `~/.waldo/relay/state` and commits at most once a
minute (`--interval`). `GET /runs/<series>` says where a series' records and packages go and which
segment is current; `/packages/<sha256>` serves packages to anyone and takes them, signed, from a
segment's identities ([ADR 0003](docs/adr/0003-join-a-run-with-one-command.md)). `spike/run.yaml` is the stand-in run, `runs/relay-spike-v1` in
waldo-join-runs; the scripts run with [uv](https://docs.astral.sh/uv/).

`waldo-join <run url>` joins a series from a contributor's machine, asking for an identity, a
sign-off email and a throttle the first time (ADR 0003). It needs `git-remote-relay` beside it.
