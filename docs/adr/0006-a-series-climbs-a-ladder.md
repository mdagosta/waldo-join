# ADR 0006: A series climbs a ladder

Status: proposed
- Date: 2026-12-07

## Context

A series rolls the same run file forever ([0004](0004-segments-roll-themselves.md)), so it never
knows when its work is done. Within one run, join's `gates:` (0003) already give a stage a goal
and decide it with the merge. What's missing is gmk's ladder (`composes/README.md` in waldo) for a
series: a rung is a goal fixed before training, and only a passing rung moves the series on.

## Decision

The signed series plan lists rungs. Segments roll within a rung until its gate passes, then the
series moves to the next rung from the passing merge. Every reader re-derives it, as in 0004.

- **The plan's `ladder:`** lists rungs in order. Each has a name, a template run file in the runs
  repo, the files a segment needs beside it (a tokenizer, an evaluation BOM), each pinned by
  sha256, and a budget in decided rounds:

  ```json
  {"kind": "waldo-join-series", "series": "code", "version": 2, "organizer": "ssh-ed25519 ...",
   "early": 3, "admit": "anyone", "waldo": "main",
   "ladder": [
     {"rung": "base-20m", "template": {"path": "series/code/base-20m/run.yaml", "sha256": "..."},
      "files": {"tokenizer.json": "..."}, "rounds": 400}]}
  ```

  A plan with no `ladder:` rolls its last run file, as in 0004.
- **A template is a run file without a segment's own parts**: no name, `base:` or `identities:`.
  Its gate is join's `gates:` entry, and a rung without one is refused. Changing the gate is a new
  plan version.
- **`heldout_loss_at_most` can be a map** from unit to limit, so a gate can hold each language to
  its own loss. The gate result records each unit's loss on the merge.
- **The segment's sidecar says where it is:** `rung:`, and `spent:`, the rung's decided rounds
  before it.
- **When a segment ends, the relay rolls by its gate:**
  - passed: the next rung's template, based on the passing merge, `spent: 0`; after the last
    rung, the series is done;
  - not passed, or ended early for a newcomer: the same rung's template again, `spent:` added up;
  - budget spent without a pass: nothing rolls, and the series waits for a new plan version.
- **Segments are written from the template**, not the last run file, so a new plan version takes
  effect at the next roll.
- **The first segment is the organizer's:** `relay.py start <series>` writes it from the first
  rung's template, and the organizer signs it.
- **`PROTOCOL` goes to 2.**

## Consequences

- A series has a direction, and a treadmill is a rung whose gate never passes, which its budget
  stops.
- The organizer's work is the ladder, signed once and revised by version. A threshold can come
  from the first rounds' curve: start with a gate out of reach, then sign the real one.
- A new rung keeps the tokenizer and architecture of the passing merge. A rung that grows the
  model or starts fresh needs join to accept that base; that's a later decision.
- The page can show the rung, rounds spent of its budget, and the last gate's losses by language.

## Open questions

- Whether passing the last rung should finish the series or keep training on it.
- Whether a fine-tuning rung needs an evaluator per unit, not per run.

## Alternatives

- **One long segment per rung with a large `extra_rounds`:** newcomers end segments early
  (0004), so a rung spans segments anyway, and moving to the next rung still needs someone.
- **Templates inline in the plan:** run files as strings in JSON, unreadable to whoever signs
  them; a pinned hash signs the file as well.
