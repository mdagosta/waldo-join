# ADR 0001: Commit signed join records through an untrusted relay

Status: proposed
- Date: 2026-12-02

## Context

`waldo model join` ([waldo ADR 0088](https://github.com/openwaldo/waldo/blob/main/docs/adr/0088-distributed-training-through-signed-records.md))
has contributors push signed records to a run's git repository. On GitHub that
takes write access per contributor, and a push or pull request per record runs
into GitHub's limits. A contributor should need only a key listed in the run.

## Decision

A relay takes records over HTTPS and commits them to runs repositories as a
GitHub App, `waldo-join`, which can write contents in the repositories it is
installed on and nothing else.

- `POST /records` sends a record's path, the record, and its signature. The
  relay accepts it only if the path is a record's place in a run
  (`runs/<run>/rounds/round-NNNN/{claims,submissions,merges}/`), its kind, run,
  round and name match that place, its identity is in the run file with the key
  that signed it (`ssh-keygen -Y verify`, namespace `waldo-join`), and nothing
  is at that path yet, nor at one differing only in case. It answers 201 accepted, 409 taken, or 422 refused with
  a reason. The same record sent again is accepted again.
- Each record comes with its contributor's DCO sign-off as its identity
  (`Signed-off-by: <identity> <email>`, as join's `commit -s` writes it), and
  the relay's commit carries one per contributor. It has no `Co-authored-by`.
- Accepted records are kept in the relay's database until they are committed,
  in batches at most once a minute: GitHub allows about 500 content-creating
  requests an hour, and a commit takes three. A 409 for a queued record commits
  the waiting batch first, so the record holding the path is in git before the
  relay answers; if the last commit was under 10 seconds ago, the 409 waits out
  the rest first.
- The relay reads each repository from its own git clone, and spends the App's
  API calls only on commits.
- The App is installed on runs repositories only, never on this one.

## Consequences

- Contributors need no GitHub account. Commits are `waldo-join[bot]`'s, signed
  by GitHub, and land on no one's contribution graph.
- The relay is not trusted. It can delay or drop records but not forge or alter
  them: every reader verifies every signature from the repository. Anyone can
  run another relay, and the repository stays the whole record.
- A claim is settled when the relay answers, up to a minute before its commit.
- A record's signature, not its commit, says who made it. A sign-off's email
  is the contributor's to give (join's default is `<identity>@waldo.invalid`)
  and isn't signed: it's attribution, not provenance.
