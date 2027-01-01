# ADR 0003: Join a run with one command

Status: proposed
- Date: 2026-12-02

## Context

Records reach the runs repository through the relay
([0001](0001-commit-signed-records-through-an-untrusted-relay.md),
[0002](0002-reach-the-relay-through-a-git-remote-helper.md)), but a contributor
still has to set up git, a key and a throttle, and the weights don't travel:
`waldo model join` takes only a `file://` store, and each record's `url` is a
path on its publisher's disk. Joining should be one command, with waldo unchanged.

## Decision

`waldo-join <run url>`, from this repository, sets up a machine, keeps the
store in step with everyone else's, and runs `waldo model join` under a
thermostat.

- The run url is the relay's page for a series (`https://mdagosta.com/waldo/runs/<series>`).
  The relay answers with the runs repository, the current segment's run
  directory and state (open, running from its first record, or finished), the
  next segment if one is announced, and where packages are kept, so a
  contributor never handles git urls. The organizer announces and finishes
  segments with `relay.py announce` and `relay.py finish`. `waldo-join` shows
  the runs repository the first time and refuses a different one later, or a
  clone of another repository with the same name.
- The first time, it asks in the terminal for an identity name, an email for
  sign-offs (default `<identity>@waldo.invalid`), and a GPU throttle, explained
  as a heat and fan budget, and, unless waldo already has one, the
  disclosure provider file waldo's exports need. It fixes what it can: it
  builds its own waldo (below), installs MLX into its own Python with uv and
  puts that first on PATH for waldo's probe, and runs `waldo index pull` when
  there's no index. Every stop ends in one command. Answers are kept in `~/.waldo/join/`.
- Every record pins the run file, identities included
  ([waldo 0088](https://github.com/openwaldo/waldo/blob/main/docs/adr/0088-distributed-training-through-signed-records.md)),
  so membership changes between runs, not during one. A long training effort is
  a series of short runs, segments, each starting from the last one's final
  merge (`base:`, pinned by hash), and the run url names the series.
  `waldo-join` prints the identity's public key, and the organizer adds it to
  the next segment's run file.
- Each segment may have a sidecar beside its run file, `runs/<run>/waldo-join.yaml`
  (join refuses unknown keys in the run file): `waldo:`, a commit on
  `openwaldo/waldo` main that everyone in the segment runs, for gating and
  provenance, and `prompts:`, which waldo-join answers with each round's merge
  through `waldo model chat`, beside the loss change from the round's start;
  `mode: raw` runs them as raw continuations. `provider:` names a provider
  details file in the runs repo: who provides the model is the organizer's
  call, so waldo-join configures it without asking, and uses waldo's example
  until a segment names one.
  The merge shown is the one join decides, a quorum of the close slots'
  holders agreeing, so one contributor's record can't speak for the round.
  waldo-join builds each commit once in `~/.waldo/join/waldo`, while getting
  ready for the segment, and builds only commits on main, so a run file can't
  point contributors at other code; `WALDO=` runs a developer's own build
  instead. `relay.py next <series> --from <merge record>` writes the next
  segment's run file and sidecar, stamping main's head, for the organizer to
  review, commit, push and announce; it pins only a decided merge, and
  checks the new files read back as written.
- Until a segment lists it, `waldo-join` waits with the key line on screen, shown once. In a
  series with a plan, it signs up instead ([0004](0004-segments-roll-themselves.md)).
  A series that isn't announced yet is checked less often, from every minute
  to every five, and every minute again once it is.
  While the current segment finishes, a newcomer's `waldo-join` gets ready for
  the next one: it downloads the latest merge (the next run file's `base:`),
  runs `waldo model forecast` on the run file as a preflight with the heat before
  and after, and verifies the series' records, showing each as it goes. A unit's
  data comes with its first pass: waldo has no command to fetch it ahead.
- It stays running from segment to segment: when one is complete it waits for
  the organizer to announce a segment that lists it, and it stops once the
  series' last segment is finished with none after it. So the organizer
  announces the next segment before finishing the current one. (2027-01-01,
  relay-chores: it no longer stops; after a finished segment it waits for the
  next, as between segments, until the user stops it.)
- A series compares its segments with a gate on a fixed evaluation set, the same
  in every segment's run file: each segment's held-out records are seeded by its
  run's name, so a later segment's may include records an earlier one trained on.
- Run files name one store path for every machine, `file:///var/tmp/waldo-join`,
  which any user can create on macOS and Linux and which survives a reboot.
  Between join passes (`--once`), waldo-join uploads the packages its identity
  published there and downloads every package the run's records name that it
  doesn't have, checking each file against the sha256 the signed record pins.
  `--store` keeps them in another directory than the run file's, for the tests'
  stand-in waldo to play two machines on one; waldo itself reads the run file's.
- Packages are kept by the relay's host, addressed by sha256
  (`/packages/<sha256>`): anyone can read them, and only an identity in a
  series' current or next unfinished segment can write one, signing
  `<sha256> <size> <run>` in the `waldo-join-package` namespace; a finished
  segment takes only the packages its records pin, such as a closer's merge
  that arrives after the organizer finished it, committed or still queued; a
  contributor retries its failed uploads before it stops. The relay keeps the body only
  if its sha256 matches. They're in a directory for now; a
  bucket can take its place.
- It runs join for one identity, with the relay routing (0002) set for that
  process only. The screen scrolls, one line per event, each fitted to the
  terminal's width as it's written: milestones in columns (state, time, kind,
  detail), and a status line (segment, round, units trained, what it's doing,
  throttle, heat and fan, time in the pass, next check) at most every 5
  minutes and only when it says something new; a narrow screen drops the
  least useful fields first. States use herdr's symbols (`▶` working, `?`
  needs you, `→` waiting, `✓` done, `!` failed), in truecolor unless the
  output isn't a terminal or `NO_COLOR` is set. A record the relay has queued
  is shown as queued, not refused. Everything, waldo-join's
  lines, join's and the relay's answers, goes with a time and a source to one
  log, `~/.waldo/join/logs/<identity>.log`, kept to five files of 10 MB.
- Its thermostat is waldito's, for one identity: it starts at half the
  throttle and moves join's live `gpu.throttle` with the heat, the higher of
  the CPU's and GPU's from a few macmon samples on a Mac, `/sys/class/thermal`
  on Linux. It steps only while a pass runs, and holds on readings under 20°C,
  which are power-gated parts, not cool ones; where there's no reading it says
  so and holds the throttle. On a Mac's battery it pauses instead: the throttle
  at 0, no pass, prompt or forecast started, until it's back on AC.
- It updates itself: between passes, at most once an hour, it fetches
  `mdagosta/waldo-join` main, runs the new version's `--check`, and only then
  fast-forwards its checkout and execs it with the same arguments, carrying the
  thermostat's level in the environment. A version that fails its check is
  logged, and the old one keeps running.

## Consequences

- A contributor needs the command, a supported machine, and a place in the run
  file; no GitHub or Hugging Face account, and no git setup.
- The package host is not trusted, like the relay: every package is checked
  against signed hashes before join reads it, and written only in a package
  directory, `<store>/<name>/<identity>/<dir>`, its publisher's for a record,
  never over a file already there; a store that holds the home directory is
  refused. It can withhold weights, which stalls a
  round, but not swap them. The relay could name another runs repository to a
  newcomer the first time; one with a key or an organizer's signature on the
  repository is the way past that.
- Storage and bandwidth are on the relay's host; packages are the size of the
  models, so large runs will need a quota per run.
- A newcomer waits for the current segment to end, minutes to hours with short
  segments, and starts training at once when the next one opens. Joining a
  segment under way would need identities outside the pinned run file, an
  upstream change to propose if waits prove too long.
- Training seeds include the run's name and round, so a segment samples its
  units' data afresh rather than replaying the last one's, as rounds already do.
- A second user of the same machine shares `/var/tmp/waldo-join`; packages
  are pinned by hash, so a stray file is refused, not trusted.
