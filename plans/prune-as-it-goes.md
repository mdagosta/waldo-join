# Prune as it goes

A joiner keeps everything today. The py-hello-live soak left 175 GB per identity (657 packages in
`models/`, 49 GB in `work/`) and 51 GB in the store, about 570 GB deleted by hand on 2026-12-07.
Rung 0 runs a week; it shouldn't need a person to delete anything.

## What a round still needs

The code is waldo's join package (join-utils), which owns all three places:
- `models/`: each unit an identity trained, each merge it closed, each base it imported
  (`ensure`, `work.go`).
- `work/<run>/`: `exports/` (each package as Hugging Face files, `export`) and `fetched/` (other
  identities' packages, `fetch`).
- The store, `<store>/<run>/<identity>/`: what the identity published for others (`publish`).

Round r+1 starts from round r's agreed merge (`base`). Nothing reads round r-1 again once round r
has an agreed merge: not a closer, not a gate, not a newcomer (it starts at the current base). A
package's lineage travels inside it (`origin/` closure and run BOMs, `ModelClosure`), so deleting
an ancestor's package doesn't break `CheckHistory`.

## The rule

When round r's merge is agreed in the runs repo, each identity deletes, for rounds before r:
1. its packages in `models/` (`waldo model rm`), keeping round r's merge;
2. `work/<run>/exports/` and `fetched/` for those rounds;
3. its own store copies for those rounds.

Across segments: once a segment's round 0 merge is agreed, the previous segment's `work/` and store
directories go, except its final merge, which stays in the store (step 4).

4. **Keep each segment's final merge** in the store: the base the next segment names, and a
   checkpoint of the rung for anyone to fetch or export. About one package a day.

## Steps

- [ ] Measure one rung 0 round: package size, and whether a package keeps its intermediate
  checkpoints (`checkpoint_every: 64`, 8 a round) after `artifact_selection: final`. If it does,
  dropping them when a training ends may be the bigger win.
- [ ] A failing test: three rounds on the test relay, then assert that round 0's packages, exports,
  fetched copies and store copies are gone, and round 1's merge is there.
- [ ] `prune` in join, run after a round's merge is agreed; one line in the log:
  `pruned rounds 0-3: 4.2 GB`.
- [ ] The segment rule, with its test.
- [ ] A soak on rung 0: `du` of each identity's home and the store stays flat over a day.

## Open

- Whether to keep every round's merge in the store instead of each segment's final one (about
  4x the packages; they cost little at 20M).
