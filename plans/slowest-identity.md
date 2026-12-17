# A round waits on its slowest identity: plan, for later

From the Mac (the user, 2026-12-10). On code-3, alice and bob waited hours on carol's last unit
(throttle 0.02, ETA 7h): long idle stretches for people who sleep. Mixed units
([mixed-units.md](mixed-units.md): six smaller units, the fast claiming more) should shrink it.
Measure how much after b's first segment, then weigh what follows.

**The yardstick for any of it** (the user's big goal): 500 people in one series. A design holds
only if, at 500 joiners of mixed speed, the slowest never stalls everyone and a slow machine's
work always counts. At 500 some joiner is always slow, so the tail can't be waited out; it has to
be designed for.

## The options

- **Backup copies**, as MapReduce does: an identity with nothing left to claim trains a copy of
  the slowest unit still running, and the first to finish counts. Join's replicas are most of it.
  But a copy spends a fast machine's share on work already being done, and when the fast copy
  wins, the slow machine's work doesn't count: against the goal.
- **Size the work to the identity**: `waldo model forecast` already measures each identity's
  speed at preflight. A slow identity claims a unit with fewer tokens, so it finishes with the
  rest, and the merge weighs each unit by its tokens, as `weighted-mean-f32-v1` does. Everyone
  counts. It needs forecasts that hold, and they swing with the throttle and with whatever else
  the machine is doing, so it wants re-forecasting as a unit runs, or slack.
- **Tiers by speed**: units cut to a tier's pace, claimed within the tier. Coarser than sizing
  each unit, so less exposed to a bad forecast.
- **A late unit counts in the next round** (not raised on the Mac; for comparison): the round
  closes on a deadline or a share of its units, and a unit that finishes after it is merged into
  the next round, weighted down for starting from an older base, as asynchronous local-SGD
  methods do. Nobody waits and nothing is thrown away, but the merge rule changes, and every
  closer must agree on which late units a round takes.

## Steps

- [x] `make idle RUNS=<runs clone> SEGMENTS="..."` (tools/idle.py, 2026-12-11): a round runs from
  the round before's decision to its last submission; each identity is busy from each claim to its
  submission, idle the rest. Closing, 15-45 minutes a round in which everyone waits, isn't counted.
  The four language units, version 1:

  | segment | rounds | hours | alice idle | bob idle | carol idle | worst round |
  |---|---:|---:|---:|---:|---:|---|
  | code-1 | 5 | 22.0 | 10% | 13% | 24% | carol 2.0h of 4.6h |
  | code-2 | 4 | 34.5 | 14% | 4% | 23% | carol 5.1h of 13.3h |
  | code-3 | 4 | 22.7 | 27% | 31% | 6% | bob 3.9h of 7.1h |

  code-4, b's six mixed units, its first two rounds: alice 0%, bob 21%, carol 17%, the worst
  round bob's 1.6h of 6.4h.
- [x] After b's first segment ends: code-4, the six mixed units, version 2 (the Mac, 2026-12-12):

  | segment | rounds | hours | alice idle | bob idle | carol idle |
  |---|---:|---:|---:|---:|---:|
  | code-4 | 4 | 25.5 | 1% | 15% | 15% |

  Mixed units cut the worst identity's idle from 31% to 15%. Round 2 ran 10.5h, slowed by the
  sync baseline and the DiLoCo e2e on the same GPU.
- [ ] Then pick, with the user, by the 500-joiner test.
