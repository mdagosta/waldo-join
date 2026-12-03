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

## Spike

```
./relay.py --app-id <id> --installation <number>    # key in ~/.waldo/relay/spike.pem; serves 127.0.0.1:8787
./client.py send                                    # signs a stand-in submission as alice and posts it
./client.py send --tamper --unit u01                # changed after signing: refused
./client.py check <clone of the runs repo>          # re-verifies every record
```

`spike/run.yaml` is the stand-in run, `runs/relay-spike-v1` in waldo-join-runs; the scripts run with
[uv](https://docs.astral.sh/uv/).

Next: `git-remote-relay` (ADR 0002), claims through the relay, batched commits, and a
page per run.
