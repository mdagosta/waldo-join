# Status

waldo-join trains a model with others through a relay, with one command. Rung 0 of the training
ladder, a 20M code base, runs on alice, bob and carol; the methods for merging hundreds of
contributors are measured on it (plans.md).

## main
Goal: the Mac's own work: running alice, bob, carol and the relay, the experiments' Mac steps,
  review, merges, pushes.
Next: coding-1 trains, in a new series `coding`: diloco-1's setup with 12 mixed units a round, from
  code-4's final merge, to test merging groups of units (runs/coding-1, announced 2026-12-17). The
  three started on it at 00:21 on main's checkout and `waldo-52cc1c8`
  (`~/.waldo/join/coding-launch.txt`), in the alice, bob, carol and relay tabs of "waldo-join mac";
  code-7 was stopped. Compare its merges with diloco-1's (3.129, 3.067, 2.995, 2.904).
  The prune leak's fix is in: `waldo-52cc1c8` is join-diloco 52cc1c8 with join-utils 43bc94a, and its
  first pass freed 10-17 GB per identity (`~/.waldo/join/code-1-du.txt`); still to check `du` before
  and after coding-1's end (plans.md, "Next: the prune leak"). Then diloco-2 (plans.md, "Merging at
  500"); the 64-record check is done.
Needs me: none.
Found:
- waldo-join's `decided()` is still looser than join's reading of a round in two checks: a merge's
  stage and its gate (`gated`), which need join's schedule. A quorum of closers would have to sign
  such merges for the relay to prune or roll on one join doesn't take.
- One full `make test` run of four failed on 2026-12-13 and the output wasn't kept; three reruns
  passed. Likely the timing-sensitive test noted under 58ce0e7. To catch it: `make test > log 2>&1`
  until it fails, then `grep -A25 '^FAIL' log`.
- Three identities on one Mac run three thermostats on one GPU's heat (ADR 0005 assumes one per
  machine), each throttling its own process low; a minute's 1.5 s macmon sample often lands between
  steps, reading under 20°C ("---"), and the thermostat skips that minute. To check: `grep
  "thermostat: idle, no reading" ~/.waldo/join/logs/alice.log`.
- "<segment> ends after round N, for dave" shows even when round N was the segment's last anyway
  (live-31, 2026-12-06 20:28).
- `relay.py next` refuses an absolute `--from` path (`RECORD.fullmatch` on the path as given): from
  waldo-join/, `--from <runs clone>/runs/<run>/rounds/round-0000/merges/alice.yaml` is refused, and
  the relative path from the runs clone works (2026-12-03). Accept either.
