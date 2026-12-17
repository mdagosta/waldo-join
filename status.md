# Status

waldo-join trains a model with others through a relay, with one command. Rung 0 of the training
ladder, a 20M code base, runs on alice, bob and carol; the methods for merging hundreds of
contributors are measured on it (plans.md).

## main
Goal: the Mac's own work: running alice, bob, carol and the relay, the experiments' Mac steps,
  review, merges, pushes.
Next: the prune leak (plans.md, "Next: the prune leak"): its fix is on waldo's join-utils, planned in
  waldo by the waldo mac session and worked in waldo dev; here, build `--waldo` from it, restart the
  three, and check `du` at a segment roll. Meanwhile code-7 trains on main's checkout and
  `waldo-8ffc1fb` (`~/.waldo/join/launch.txt`), in the alice, bob, carol and relay tabs of
  "waldo-join mac"; then diloco-2 and the 64-record check (plans.md, "Merging at 500").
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
