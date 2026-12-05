# ADR 0005: A thermostat that keeps the fan off

Status: proposed; its numbers wait on calibration
- Date: 2026-12-04

## Context

waldo-join trains on people's own laptops, often overnight, and should pause as
their day gets in the way. The GPU throttle (`gpu.throttle`, from
`WALDO_GPU_THROTTLE`) is a thermal budget, not a share of compute: it exists so
training doesn't spin the fan. Gentle and patient beats fast.

ADR 0003 took waldito's thermostat: every minute while a pass or the prompts
run, from the higher of the CPU's and GPU's temperatures, halve the throttle
above 42°C or when a fan spins, step down above 38.5°C, climb below it, faster
under 35°C. The live check showed those numbers fight the goal:

- py-hello-live-6, overnight: a mean throttle of 0.022 against a 0.25 budget,
  and the fan never spun. Each minute: `0.01 -> 0.02 at 34C`,
  `0.02 -> 0.00 at 42C`, `0.00 -> 0.01`. Three rounds would take over a day,
  where v11 took 7.4 hours at a fixed 0.30, also with the fan off.
- At near-zero work the GPU idles at 36°C, between COOL and WARM, so any burst
  reaches WARM or HOT. The CPU isn't the cause: it read 12-28°C, under the GPU.
- On the M2 Max, 0.25 kept the fans at 0 at about 50-60°C, and 0.36 didn't
  (about 1,550 RPM at 67-74°C). The fan comes on some 20°C above HOT.
- 42/38.5/35 were waldito's code defaults, not what ran: its `launch.env` on
  the M2 Max set HOT 55, WARM 50, COOL 38. Until this decision is built,
  waldo-join uses those.

Where a fan comes on differs by Mac and by user: a MacBook Pro's fans rest at
0 RPM, a Mac mini's and a Mac Studio's spin at idle, a MacBook Air has none,
and fan-control apps set their own floors. Temperature lags power by minutes,
so a thermostat that climbs fast overshoots.

## Decision

The fan is the signal; temperature only paces the climb.

- **The reading** stays the higher of the CPU's and GPU's average temperatures
  from a few `macmon` samples, with the fastest fan; both make heat and run the
  fans. Under 20°C (68°F) is a power-gated part, not a cool one: hold.
- **The fan's rest** is the lowest speed seen while nothing trains, 0 on most
  laptops. A fan above its rest by more than a margin is a fan that came on.
- **When the fan comes on, halve** the throttle, to 0 below a tenth of the
  budget. Remember the temperature it came on at, less a margin, as this
  machine's ceiling.
- **At or above the ceiling, hold:** no climb, no cut. Before the fan has come
  on, the ceiling is a default from calibration.
- **Below the ceiling, climb** a small step a minute, smaller within a few
  degrees of it, so the level approaches the fan-on point instead of overshooting it.
- **Above HOT, halve**, even with the fan at rest. A MacBook Air has no fan,
  so no fan ever comes on there, and HOT is its only cut; the same goes for a
  machine whose fan isn't readable.
- It steps only while a pass or the prompts run. From 0, a cold or missing
  reading steps to 0.01, so a paused GPU can't hold it at 0.
- The level starts at half the budget, lives in memory, and carries through a
  self-update's exec in `WALDO_JOIN_LEVEL`. The learned ceiling lives in memory
  only: each waldo-join process rediscovers it the first time the fan comes on,
  which is gentle enough. One identity, so one thermostat, per machine.
- **Each minute's reading goes to the log while training:** the CPU's and GPU's
  temperatures, GPU and chip watts, the fan, and the throttle with any step.
  Every run is calibration data, and the log shows why each step was taken.
  The screen moves at waldito's pace instead, the heat in a status line at
  most every 5 minutes (ADR 0003), so a night's training doesn't scroll
  thousands of lines past the user. A machine without a fan logs `fan n/a`.

The numbers (the default ceiling, the margins, HOT and the climb steps) come
from the live runs' logs: each minute pairs a throttle with the heat and fan it
made. The default ceiling sits a few degrees under the warmest reading with the
fan at rest. A MacBook Air's throttling point sets HOT, if one is at hand.
Until then it starts from waldito's, as waldo-join runs now: HOT, WARM and COOL
at 55, 50 and 38°C, and steps a tenth of the budget: half a step up under COOL,
a quarter from COOL to WARM (waldito took a whole one under COOL less 7°C).
waldito also read the GPU alone, where this keeps the CPU beside it, and
cooled down between rounds (at least `COOLDOWN` minutes, then until the fan
stopped), which waits on the same logs.

## Consequences

- A training Mac settles just under the temperature its own fan comes on at,
  rather than at a fixed number tuned on one machine.
- The fan may come on once per process start, to teach the ceiling, unless the
  default is already under it.
- Two identities on one Mac (the live checks) run two thermostats on one
  reading, and cut together; a real contributor has one.
- On battery it shouldn't train at all; that's a separate check, not the
  thermostat's.
- Leaning in while the machine is idle overnight (macOS `HIDIdleTime`) could
  raise the ceiling later; not in this change.

## Alternatives

- **Raise HOT, WARM and COOL** for max(cpu, gpu): simpler, but still one Mac's
  numbers, and blind to a fan already spinning at a lower temperature.
- **The fan alone**, climbing whenever it's at rest: the fan lags too, so it
  overshoots into fan-on every cycle; and a MacBook Air has none.
- **Drop the CPU** from the reading: a hot CPU runs the fan too.
- **A state file** for the learned ceiling: survives restarts, but it's another
  file to keep right for a machine whose room and load change, and relearning
  costs one fan-on per start.
- **A separate thermal logger** beside waldo-join (waldito's `thermal-log.sh`):
  a second process to remember to start, logging apart from the throttle it
  explains.
