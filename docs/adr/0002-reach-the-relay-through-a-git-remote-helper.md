# ADR 0002: Reach the relay through a git remote helper

Status: proposed
- Date: 2026-12-02

## Context

`waldo model join` commits each record in its clone of the runs repository and
runs `git push`. The relay ([0001](0001-commit-signed-records-through-an-untrusted-relay.md))
should work with waldo as it is, with nothing to change upstream.

## Decision

`git-remote-relay`, from this repository, is a git remote helper: git runs it
for a push to a `relay::<relay url>` address.

- A contributor sends pushes to a runs repository through a relay with one line
  of git config; fetches still go to the repository:

  ```
  git config --global url."relay::https://mdagosta.com/waldo/".pushInsteadOf https://github.com/mdagosta/waldo-join-runs
  ```

- The helper gives git the repository's branch from `git ls-remote`, so a push
  that isn't a fast-forward is refused as it would be anyway. Otherwise it
  sends each record the pushed commits add, oldest first, to the relay, and
  reports the push accepted if every one is, or rejected with the relay's
  reason.
- `join` handles a rejected push as it does today: it pulls, finds the slot
  held, and stands down. When the relay's commit arrives, `pull --rebase` drops
  join's own commit, whose files are already there.

## Consequences

- waldo is unchanged. A native `--relay` could come later, if waldo wants one.
- Only records go through: the helper refuses a push that adds or changes any
  other file. The contributor's commit messages stay local; the relay writes
  its own.
- The setting applies to every clone of that repository on the machine, which
  is the point: contributors can't push to it directly.
