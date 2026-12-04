# ADR 0004: Segments roll themselves

Status: proposed
- Date: 2026-12-04

## Context

A series is a chain of segments, each a run file whose `base:` is the last one's decided merge
([0003](0003-join-a-run-with-one-command.md)). Rounds inside a segment run themselves; the boundary
doesn't. Today the organizer, for every segment:

- runs `relay.py next`, reviews its run file and sidecar, adds the keys newcomers sent them,
  commits, pushes, and announces it;
- finishes the last one with `relay.py finish`.

The live check (py-hello-live-3 to -6) needed that each time, and a newcomer waited on a person to
copy their key line into a file. A real run (stack-v2-edu: about 100,000 rounds) is long segments
rolling on a schedule, with people coming and going; nobody should press Enter per segment, or be
awake for a newcomer to start.

The relay can't be trusted (0001): whatever it writes, every reader has to be able to check.

## Decision

The organizer signs the series' rules once. Newcomers sign a request to join. The relay writes
each next segment from those and from the decided merge, as `relay.py next` does today, and every
reader re-derives it before joining.

- **The series plan** is `series/<series>.yaml` in the runs repo, signed by the organizer's key
  (namespace `waldo-join-series`), the signature beside it:
  - `organizer:`, the public key that signs the plan; the relay pins it when the series is
    created, and a later plan must be signed by the same key;
  - `rounds:`, the rounds each segment runs before it rolls;
  - `early:`, the fewest rounds a segment runs before a newcomer's request can end it early;
  - `admit:`, `anyone` or a list of keys; and `paused: true`, to stop rolling and admitting;
  - `waldo:`, `main` to stamp main's head into each segment, or a commit to hold;
  - `prompts:`, by stage, and `mode:` and `provider:`, carried into each segment's sidecar;
  - `drop:`, identities to leave out of the next segment.
- **A join request** is a signed record, `series/<series>/requests/<identity>.yaml` (kind
  `waldo-join-request`): the series, the identity, its public key, an email for its sign-off, and
  a time, signed with that key, which proves the requester holds it. waldo-join posts it to the
  relay the first time it starts, instead of printing a key line; the relay checks the signature
  against the key in the record, refuses a name the series already holds with another key, and
  commits it like a claim, with the requester's DCO sign-off. Under an allowlist, a key that isn't
  listed is told so, with the key to send the organizer.
- **A request ends the segment early.** When a request is admitted during round k, and the segment
  has run at least `early:` rounds, the relay marks it on its page as ending after round k. Round k
  finishes as usual: units in flight train, and its closers close it. Nothing is thrown away, since
  round k+1 can't start before round k is decided, and waldo-join runs join one step at a time
  (`--once`): before each step it reads the page, and once round k is decided it starts no step in
  a segment that ends there. A newcomer waits at most for the round in flight.
- **The relay rolls the segment** when the current one's last round is decided, or the round it
  was marked to end after, in one commit:
  - `runs/<next>/run.yaml`: the last one renamed, with `base:` from the decided merge, the
    plan's `rounds:`, and its identities plus each admitted request's, less `drop:`;
  - `runs/<next>/waldo-join.yaml`: the plan's `waldo:` (main's head, if `main`), prompts for the
    stage, `mode:` and `provider:`;
  - a commit message naming the plan's commit, the decided merge record, each request admitted,
    and the request that ended the segment early, if one did.

  Then it announces the next segment and finishes the last, as `announce` and `finish` do now.
  Paused, it does neither.
- **Every reader re-derives a segment before joining it.** waldo-join takes the last segment's run
  file, its decided merge (by join's rule, 0003), the plan at the commit named, and the requests
  admitted, verifies each signature, builds the next run file and sidecar the same way, and
  joins only if they match what the relay wrote. A segment that ended early must have run at
  least `early:` rounds, with a request committed before its last round was decided. A relay that adds an identity no request
  signed, changes the base, or departs from the plan is caught by every machine, the way a forged
  record is.
- **The rule for writing a segment** moves into waldo-join, beside `sidecar()` and `decided()`, so
  the relay and every reader run the same code. `relay.py next` stays, for an organizer who rolls
  by hand, and writes with that same rule.
- **Every client follows the same rules, so every client updates first.** An old waldo-join
  doesn't read end marks, and would start round k+1 in a segment that's ending. The page names
  `client:`, the oldest waldo-join commit that can follow the series, and the relay raises it
  before it first uses a new rule. A client older than that updates itself before its next step,
  not within the hour; one that can't (not a clean `main` checkout, or the new version fails its
  `--check`) stops joining and says why, rather than train in a segment it can't follow.
- **Nothing changes in waldo.** join still sees an ordinary run file per segment, pinned by its
  hash in every record.

## Consequences

- A newcomer runs one command and trains from the next round, with no one to wait on but the
  round in flight, once the segment has run `early:` rounds. A boundary is cheap, since the base
  is a merge every machine already holds and the roll is one commit. People joining too often
  makes segments short, down to `early:` rounds: a good problem to have.
- Self-update becomes part of the protocol, not a convenience: a series can only use a new rule
  once its clients have it. Getting the update right, between passes, with a failed `--check`
  leaving the old version running, comes before any of this ships.
- The organizer's work moves from each segment to the plan: write it once, sign it, and change it
  when the rules change. Provenance runs from the signed plan, through the relay's commit, to each
  run file and every record that pins it.
- The relay becomes a writer of run files, not only a carrier of records. It still holds no
  secret that a reader trusts: a run file it writes is accepted only if it re-derives.
- `admit: anyone` lets anyone in. That's safe within what provenance proves, identity and
  integrity: a newcomer's units need an agreeing replica, and the gate refuses a worse merge.
  It doesn't stop one person running many identities to agree with themselves; that's outside
  this design's scope, and the allowlist is for organizers who need a gate.
- Identities carry forward until dropped. An identity that stops showing up costs nothing, since
  only the identities present claim units and close slots. Letting idle ones lapse over time is
  for later.
- Rolling on time, rather than on rounds, isn't here, though an end mark set by the clock would
  do it the same way a request does.
- Corpora still have to reach contributors (the live check's finding 7d): run files name corpora
  in the organizer's index. That's a separate decision, needed before the relay goes public.
- Replaces the `relay.py advance` idea.

## Open questions

- **Who the organizer is:** a key of its own, as drafted, or one of the series' identities, with
  the power to sign the plan. Either way the plan is signed and pinned; which key is left open.
- **Identities that go idle:** whether they lapse after some segments without a record, and who
  decides.

## Alternatives

- **The organizer keeps writing segments, with the relay collecting requests:** no trust change,
  but a person on every boundary, which is what this removes.
- **The relay writes segments, and readers trust it:** simpler, but it would make the relay
  trusted, against 0001.
- **Join requests as plain HTTP, not records:** fewer commits, but a request would leave no signed
  trace of who asked, and when.
- **Identities outside the pinned run file, upstream in waldo:** lets people join mid-segment; a
  bigger change to join's records, left until waits prove too long.
