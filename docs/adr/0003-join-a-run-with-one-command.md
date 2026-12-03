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
  segments with `relay.py announce` and `relay.py finish`.
- The first time, it asks in the terminal for an identity name, an email for
  sign-offs (default `<identity>@waldo.invalid`), and a GPU throttle, explained
  as a heat and fan budget; it checks for uv, waldo and a training runtime and
  says how to install what's missing. Answers are kept in `~/.waldo/join/`.
- Every record pins the run file, identities included
  ([waldo 0088](https://github.com/openwaldo/waldo/blob/main/docs/adr/0088-distributed-training-through-signed-records.md)),
  so membership changes between runs, not during one. A long training effort is
  a series of short runs, segments, each starting from the last one's final
  merge (`base:`, pinned by hash), and the run url names the series.
  `waldo-join` prints the identity's public key, and the organizer adds it to
  the next segment's run file.
- While the current segment finishes, a newcomer's `waldo-join` gets ready for
  the next one: it downloads the latest merge and the segment's data, runs a
  preflight, measures its speed and heat at the chosen throttle, and verifies
  the series' records, showing each as it goes.
- A series compares its segments with a gate on a fixed evaluation set, the same
  in every segment's run file: each segment's held-out records are seeded by its
  run's name, so a later segment's may include records an earlier one trained on.
- Runs share one store path on every machine, `file:///var/tmp/waldo-join`,
  which any user can create on macOS and Linux and which survives a reboot.
  Between join passes (`--once`), waldo-join uploads the packages its identity
  published there and downloads every package the run's records name that it
  doesn't have, checking each file against the sha256 the signed record pins.
- Packages are kept by the relay's host, addressed by sha256
  (`/packages/<sha256>`): anyone can read them, and only an identity in a
  series' current or next unfinished segment can write one, signing
  `<sha256> <size> <run>` in the `waldo-join-package` namespace. The relay
  keeps the body only if its sha256 matches. They're in a directory for now; a
  bucket can take its place.
- It runs join for one identity, with the relay routing (0002) set for that
  process only, and shows each pass with the machine's heat, fan and throttle,
  as waldito's launcher does.

## Consequences

- A contributor needs the command, a supported machine, and a place in the run
  file; no GitHub or Hugging Face account, and no git setup.
- The package host is not trusted, like the relay: every package is checked
  against signed hashes before join reads it. It can withhold weights, which
  stalls a round, but not swap them.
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
