# The relay at 500 identities, without GPUs

_Measured 2026-12-21 on toward-500, in the dev container: `make load N=500` (tools/load.py). What's
still open is in plans.md._

Everything so far ran with three identities and 12 units at most. tools/load.py sets up the
relay the way tests/test_relay.py's `World` does: sqlite, a scratch bare runs repo and 501 fresh
ed25519 keys (the organizer's and j001-j500). Then:
- The series plan lists j001-j003 as `own`, and they start load-1.
- The other 497 sign up with join requests.
- load-1's one round is closed, and the relay rolls load-2 with all 500 at `replicas: 2` (250 units).
- Round 0 of load-2 is posted: 500 claims, 500 submissions, and three closers' claims and merges.

Each record is signed with its identity's key and goes through `Relay.submit`, the code behind
`POST /records`. It does not go over HTTP, so the server's own overhead isn't counted. There are
no packages: a record names
a hash and nothing is uploaded or fetched. All of it landed: 497 requests admitted, the roll to 500
with two replicas, 1006 records taken and none refused, and the round decided.

## What it measured

| What | N=500 |
|---|---|
| A join request (`Relay.request`) | 25 ms mean, 28 ms p95; 497 took 12.4 s |
| A record (`Relay.submit`) | 51 ms mean, 55 ms p95, 66 ms max; 1006 took 51 s |
| Batch commits for the round | 3: 500 claims in 2.3 s, 500 submissions in 2.7 s, the closing (6) in 0.08 s |
| Batch commit for the 497 requests | 1, 1.9 s |
| The roll to load-2 (`Relay.rolls`) | 2.7 s; the run file is 58 KB |
| The runs repo's growth in a round | 2012 files (each record and its `.sig`), 517 KiB, mostly in packs; 3 commits, one a batch |
| The relay's reader pass, cold (`Relay.records`) | 45 s for 1006 records, one `ssh-keygen` each |
| `decided()` / `rolled()` over the round | 1.2 ms / 67 ms |

Where a record's 51 ms goes, timed apart by a scratch script on the same machine (`make load`
doesn't reproduce this split):
- 39 ms: reading the run file. `check()` calls `run_plan()` for every record, which parses the
  whole 58 KB run file with PyYAML. It scales with N: 8 ms at 100 identities, 39 ms at 500, 77 ms
  at 1000.
- 3.3 ms: one `ssh-keygen -Y verify`.
- 4 ms: a `git fetch` of the local clone. Against GitHub it would take longer.
- The rest: sqlite, `ls-tree` for the case-twin check, and `edited()` (cached for each tip).

The cold reader pass costs the same 45 ms a record, for the same reason: `Relay.records` calls
`check()`. waldo-join's own reader (`records()` in the helper) parses the plan once and only
spends `ssh-keygen` and two `git show` calls a record. That would be about 3 s for the signatures
plus the git calls, but it wasn't measured here.

## Early ends

These weren't measured; they follow from `rolled()` (waldo-join, "An early end ..."). A segment
ends early as soon as anyone is waiting to join, it has at least `early` decided rounds (2 in
series/code.yaml), and its last round's gate didn't refuse. With joiners arriving through the
day at 500, someone is nearly always waiting, so **nearly every segment ends after two rounds**.
At a round of 2-3 hours, that is a new segment every 4-6 hours.

Each new segment costs:
- a 58 KB run file and its sidecar in the repo (the run file is 113 KB at N=1000);
- a roll of about 3 s;
- every reader re-deriving it (67 ms);
- a new claim on every unit for everyone.

The momentum carries across segments (`across_segments: true`), so the merge isn't hurt. The repo
grows by the run file as well as the round's 0.5 MB. Joiners waiting only between segments is what
`early` is for. At 500 that wait is at most two rounds.

## The packages, by arithmetic

A 20M model's package is about 40 MB. In each round, through the relay's package store:
- **In:** 500 submissions × 40 MB = **20 GB**, plus three merges.
- **Out to joiners:** each of 500 fetches the round's merge = **20 GB**.
- **Out to closers:** each of three closers fetches 250 accepted-replica candidates, scoring both
  replicas of a unit = 500 × 40 MB × 3 = **60 GB**. If closers fetched only one replica a unit, it
  would be 30 GB.

That is about 100 GB a round. Over a 2.5-hour round it averages about 90 Mbit/s, but it doesn't
come evenly:
- When a round is decided, all 500 joiners fetch the same 40 MB at once. If that takes 5 minutes,
  it is 20 GB at 530 Mbit/s.
- The closers' 60 GB comes as the round ends.

**With carried optimizer state** (`carry_optimizer`, waldo's join-build; join-stack, 2026-12-26), a
unit's package keeps its AdamW m and v as well: two float32 copies of the weights, about 160 MB at
20M, so about 200 MB a package in either arm. `make load` posts no packages, so this is arithmetic
too, with closers fetching whole packages as they do today:
- **In:** 500 × 200 MB = **100 GB**.
- **Out to closers:** 500 × 200 MB × 3 = **300 GB**.
- **Out to joiners:** about **100 GB**. With `merged`, each of 500 fetches the merge with its
  merged state (200 MB). With `unit`, each fetches its unit's accepted package from the round
  before.

That is about 500 GB a round, five times as much, or about 450 Mbit/s averaged over 2.5 hours. The
relay takes it as it takes any package: uploads stream to disk in 1 MiB chunks, hash-checked.
Prune keeps what the next round's claimants fetch (the last decided round's packages). But
`--max-package` (2 GiB a file) is passed by the state file at about 270M parameters, and by the
weights themselves at about 540M.

## What breaks first, and a fix for each

The fixes are later topics, not this branch. Fixes 2 and 3 are in since (below).

1. **The package traffic.** Nothing else here comes close to 0.5 Gbit/s bursts and about 100 GB a
   round through one process. *Fix:* keep packages in an object store (S3 or R2, content-addressed
   by sha256). The relay keeps `authorize()` and hands out short-lived signed URLs, so the bytes
   never pass through it. A closer would also fetch one replica a unit, plus the second only when
   the first disagrees with the scores.
2. **A record costs O(N), so a round costs O(N²), all under the relay's one lock.**
   - At 500, a round's records hold the lock for 51 s, and 500 claims arriving together queue for
     25 s.
   - At 1000, it would be about 88 ms a record and 176 s a round. A burst of 1000 claims would
     queue for 88 s, against a push timeout of 120 s (git-remote-relay:59).
   - *Fix:* cache `run_plan()` by the run file's blob hash. A run file can't change once its rounds
     begin (`edited()`), so the cache never goes stale, and a record drops to about 12 ms at any N.
3. **A cold reader pass holds the lock.**
   - `Relay.rolls` runs `Relay.records` inside `self.lock` (relay.py:589).
   - The first pass after a restart, when `self.checked` is empty, takes 45 s at 500 and about 180 s
     at 1000. Every POST waits for it, and at 1000 pushes time out.
   - *Fix:* the same cache cuts it to about 6 s at 500 (1006 × 6 ms). Beyond that, check signatures before taking
     the lock: `check()` only reads the repo, and the blob ids key `self.checked`.
4. **The run file grows with N, once a segment.** It is 58 KB at 500, and with early ends that is
   4-6 a day. It is a small cost next to the round's records, and fine for now. *Fix, if it
   matters:* list identities once, in the series' requests, and let the segment name only the
   ones dropped and the ones added.

## After fixes 2 and 3 (relay-hardening, 2026-12-29)

`run_plan()` is cached by the run file's text, `submit()` checks a record's signature before it
takes the lock, and `rolls()` warms the reader pass before it does. The same `make load N=500`, in
the dev container:

| What | Before | After |
|---|---|---|
| A record (`Relay.submit`) | 51 ms mean, 54 ms p95; 1006 took 51 s | 12 ms mean, 14 ms p95; 1006 took 12 s |
| A join request (`Relay.request`) | 24 ms mean | 15 ms mean |
| The reader pass, cold (`Relay.records`) | 45 s | 6.0 s, and no longer under the lock |
| Batch commits, the roll | 2.4 s, 2.8 s; 2.7 s | the same |

A record's 12 ms is the whole call; the signature check (3.3 ms) is now outside the lock, so
less than 9 ms of it holds the lock. At 1000 the run file's parse would have made a record 88 ms;
now it stays about the same at any N.

Things that held up at 500:
- the batch commits (3 a round, under 3 s each);
- the repo's growth (0.5 MB a round);
- the sign-ups (25 ms each);
- `decided()` and `rolled()`.
