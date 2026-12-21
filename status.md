# Status

waldo-join trains a model with others through a relay, with one command. Rung 0 of the training
ladder, a 20M code base, runs on alice, bob and carol; the methods for merging hundreds of
contributors are measured on it (plans.md).

## main
Goal: the Mac's own work: running alice, bob, carol and the relay, the experiments' Mac steps,
  review, merges, pushes.
Next: coding-2 trains, in the series `coding`: diloco-1's setup with 12 mixed units a round, each
  341 steps as in diloco-1, from code-4's final merge (runs/coding-2). The three started on it at
  2026-12-18 12:54 on main's checkout and `waldo-52cc1c8` (`~/.waldo/join/coding-launch.txt`), in
  the alice, bob, carol and relay tabs of "waldo-join mac". Compare its merges with diloco-1's
  (3.129, 3.067, 2.995, 2.904).
  coding-1, before it, gave each unit 682 steps by mistake (`tokens_per_round` is each unit's, not
  the round's): its round 0 merge scored 3.150, worse than diloco-1's 3.129, with 4 times the
  tokens. It was finished after round 0 (`relay.py finish coding`); its round 0 merge is in
  `~/.waldo/baseline/models`.
  The prune leak is fixed and checked live (plans.md). Then diloco-2 (plans.md, "Merging at 500").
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
  "thermostat: idle, no reading" ~/.waldo/join/logs/alice.log`. On 2026-12-18 09:45-10:31 it held
  alice at throttle 0.00 for 44 minutes, reading 54-62°C (mostly bob's and carol's heat), with no
  status line, since nothing changed.
- On 2026-12-18 10:32-12:31 the alice, bob and carol tabs showed only `training …` each 5 minutes,
  while their logs had the full lines (`grep status: ~/.waldo/join/logs/alice.log`). The status line
  drops fields to fit the terminal width (`Screen.status`), so the tabs reported about 20 columns.
  The display was off (pmset: FullWake at 12:35), but the user has left them so many times without
  this; the cause is unknown.
- From battery-pause's vet, left as is (2026-12-19):
  - While paused, the status line and the thermostat's log say the level it had ("throttle 0.30"),
    not 0, so those minutes read as calibration data for a throttle that made no heat (ADR 0005).
  - `power()` runs pmset with no timeout and outside any try: a missing or hung pmset now stops
    passes as well as the thermostat thread (`turn()` calls it). Keep the last state on an OSError,
    and time out.
  - `power()`'s `display()` can raise on the thermostat thread, outside its try, ending that thread;
    the thermostat's own `display()` a minute later would do.
  - docs/experiments/merge-keeps-a-quarter.md copies alice's waldo-config.json to the baseline's
    home: done while she's paused, it carries `gpu.throttle` 0; add `waldo config set gpu.throttle`
    after it.
- "<segment> ends after round N, for dave" shows even when round N was the segment's last anyway
  (live-31, 2026-12-06 20:28).
- `relay.py next` refuses an absolute `--from` path (`RECORD.fullmatch` on the path as given): from
  waldo-join/, `--from <runs clone>/runs/<run>/rounds/round-0000/merges/alice.yaml` is refused, and
  the relative path from the runs clone works (2026-12-03). Accept either.
