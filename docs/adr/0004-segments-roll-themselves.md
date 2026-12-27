# ADR 0004: Segments roll themselves

Status: built (2026-12-05, 9f238a7): the relay rolls segments from the signed plan and join
requests (relay.py `roll`), and every reader re-derives them (waldo-join's `rolled`). The open
questions below are still open.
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

- **The series plan** is `series/<series>.yaml` in the runs repo, JSON (so waldo-join reads it
  with no YAML library), signed by the organizer's key (namespace `waldo-join-series`), the
  signature beside it. The organizer pushes it, as they push run files:
  - `kind: waldo-join-series`, `series:`;
  - `version:`, a number the organizer raises with each change: the relay pins the highest it has
    seen, and a reader refuses a plan when the runs repo's history holds a higher one, so an older
    signed plan can't be put back;
  - `organizer:`, the public key that signs the plan; the relay pins the first one that verifies,
    each reader holds it to the first it sees (as it holds the runs repo), and a later plan must
    be signed by the same key;
  - `early:`, the fewest rounds a segment runs before a newcomer's request can end it early;
  - `admit:`, `anyone` or a list of keys; and `paused: true`, to stop rolling and admitting;
  - `waldo:`, `main` to stamp main's head into each segment, or a commit to hold;
  - `prompts:`, `mode:` and `provider:`, written into each segment's sidecar; left out, the last
    segment's carry over;
  - `drop:`, identities to leave out of the next segment;
  - `own:`, the organizer's own identities' keys: a segment that has any other identity in it gets
    `replicas: 2`, or more if its source already runs more, so a newcomer's units have a replica to
    agree with (below, under `admit: anyone`). Otherwise, and without `own`, replicas are as the
    segment's source has them: the rung's template in a ladder, the last segment outside one. So
    outside a ladder, a 2 an outsider brought stays after they leave; the organizer writes the next
    segment by hand to go back (added 2026-12-21, PROTOCOL 3).

  A segment runs the rounds its run file schedules, by join's own rule (a gate's extra rounds
  included), and the next one inherits them; there's no `rounds:` in the plan. A run whose gate
  never passed doesn't roll: that's the organizer's call.
- **A join request** is how a newcomer signs up: a signed record, `series/<series>/requests/<identity>.yaml` (kind
  `waldo-join-request`): the series, the identity, its public key, an email for its sign-off, and
  a time, signed with that key, which proves the requester holds it. waldo-join posts it to the
  relay (`POST /requests`) when no segment lists it, instead of printing a key line; a series
  with no plan still gets the key line, once. A refused request is asked again after 10 minutes.
  The relay checks the signature against the key in the record and an email fit for a sign-off,
  and holds one identity per key per series: it refuses a name any segment or request of the
  series holds with another key, and a key that joined under another name. It commits the
  request like a claim, with the requester's DCO sign-off. Under an allowlist, a key that isn't
  listed is told so, with the key to send the organizer.
- **A request ends the segment early.** When a request is admitted during round k, and the segment
  has run at least `early:` rounds, the relay marks it on its page (`ends_after: k`) as ending
  after round k. In a ladder whose rung names `gate_tokens`, the tokens the segment trained carry
  into the next, so early ends can't keep a rung from its gate (ADR 0006, PROTOCOL 4). Round k
  finishes as usual: units in flight train, and its closers close it. Nothing is thrown away, since
  round k+1 can't start before round k is decided, and waldo-join runs join one step at a time
  (`--once`): before each step it reads the page, and once round k is decided it starts no step in
  a segment that ends there. A newcomer waits at most for the round in flight. It ends there only
  if round k is the latest decided, comes before the segment's last, its gate (if any) passed, and
  the plan isn't paused; once round k is decided with no newcomer left (the plan dropped them,
  say), the mark clears and the segment runs on.
- **The relay rolls the segment** when the current one's last round is decided, or the round it
  was marked to end after, in one commit:
  - `runs/<next>/run.yaml`: the last one renamed, with `base:` from the decided merge, and its
    identities plus each admitted request's, less `drop:`; its first line,
    `# <next>: rolled by the relay from <merge record>`, says where it came from;
  - `runs/<next>/waldo-join.yaml`: the plan's `waldo:` (main's head, if `main`), and its prompts,
    `mode:` and `provider:`;
  - a commit message naming the plan's commit, the decided merge record, each request admitted,
    and the newcomers who ended the segment early, if they did.

  The commit is built on the very tip the relay read; if the branch moved, it tries again later.

  Then it announces the next segment and finishes the last, as `announce` and `finish` do now.
  Paused, it does neither. A roll that landed before the relay stopped is announced when it
  next looks.
- **Every reader re-derives a segment before joining it.** For a run file that says the relay
  rolled it, waldo-join reads the runs repo as it was just before the commit that added it: the
  last segment's run file and records, its decided merge (by join's rule, 0003), the plan and
  the requests. It verifies each signature, builds the next run file and sidecar the same way,
  and joins only if they match what the relay wrote. A segment that ended early must end on a
  decided round before its last, have run at least `early:` rounds, and have a newcomer among the
  requests. A relay that adds an identity no request signed, changes the base, or departs from
  the plan is caught by every machine, the way a forged record is. Readers count a record only at
  its own path, as the relay checks it, so one replayed elsewhere can't change the base. In a
  planned series, a run file without that first line is the organizer's own, by hand or by
  `relay.py next`, and carries their signature beside it (`run.yaml.sig`, and `waldo-join.yaml.sig`
  for its sidecar, namespace `waldo-join-series`), or no reader joins it; a relay that drops the
  line can't skip the re-derivation. A series with no plan is its organizer's to vouch for, as now.
- **The rule for writing a segment** moves into waldo-join, beside `sidecar()` and `decided()`, so
  the relay and every reader run the same code. `relay.py next` stays, for an organizer who rolls
  by hand, and writes with that same rule, from the last decided round's merge. It refuses a
  series whose plan has a ladder (ADR 0006), which only the relay rolls, or whose plan doesn't check.
- **Every client follows the same rules, so every client updates first.** An old waldo-join
  doesn't read end marks, and would start round k+1 in a segment that's ending. waldo-join carries
  `PROTOCOL`, a number for the rules it follows, and the page says the relay's: the relay runs the
  same waldo-join code, so deploying one with new rules raises it. A client whose number is lower
  updates itself before its next step, not within the hour; one that can't (not a clean `main`
  checkout, or the new version fails its `--check`) stops joining and says why, rather than train
  in a segment it can't follow. A client from before `PROTOCOL` doesn't look, so this rollout
  still rests on the hourly self-update. How a segment is written is one of these rules: readers
  re-derive it byte for byte, since comparing meaning would trust waldo-join's small YAML reader to
  see what join sees. A change to it raises `PROTOCOL` (PROTOCOL 5: that reader reads quoted keys, a
  space before a colon, and a flow collection past blank lines as join does; PROTOCOL 6: a roll
  carries a walk-once segment's pins and drops any segment's `seed:`, a round's decision pins the carried
  optimizer state, as join's does, and a roll keeps each identity's `hf:` account), and a machine
  keeps the segments it has re-derived through a self-update, so the segment in flight isn't checked
  again by the new rule.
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
