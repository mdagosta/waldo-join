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

- [x] Whether a package keeps its intermediate checkpoints: no. Join publishes the flat Hugging
  Face export (`publish` copies `exports/<name>`'s files), so the store, `exports/` and `fetched/`
  hold weights only; the checkpoints, 8 a unit-round, stay in `models/<name>/artifacts/checkpoints/`,
  which the rule below deletes with the rest of the round. Sizes, on the Mac: `du -sh` of an
  identity's `models/` and `work/` and of the store, before and after a round is agreed.
- [x] A failing test (join-utils, `internal/join/prune_test.go`): an identity's home and the store
  laid out as two segments' rounds leave them, then `prune` once round 1 is agreed. A three-round
  run on the test relay is join's e2e, which needs Apple Silicon (`testing/e2e/model-join.sh`).
- [x] `prune` in join, each pass after the state loads (join-utils 0345d61); one line in the log,
  which waldo-join shows: `pruned rounds 0-3: 4.2 GB`.
- [x] The segment rule, in the same test: the run the plan's base came from, all but that merge.
- [x] The store holds others' packages too, the ones waldo-join fetched into it from the relay: join
  prunes every publisher's directory there, not only its own (join-utils c3781b9).
- [x] waldo-join's sync fetched every round's packages, which would put back what join prunes: it
  now fetches nothing from before the last decided round (89fe5b2).
- [x] The relay's `packages/` kept every upload: each pass of rolls deletes the files only rounds
  before a segment's last decided one name, and a finished segment's all but its final merge; a
  file no record names yet (an upload ahead of its record) stays (f6eb2f7). Its log says
  `<series>: pruned N package file(s), 4.2 GB`.
- [x] At code-1's end only bob pruned round 3: join prunes at a pass's start, and alice and carol
  went to code-2 without another pass on code-1. Now the segment before goes as soon as the next
  one runs, all but its final merge, which goes once round 0 is agreed (join-utils 1802bd8).
- [x] Checkpoints after all: a trained unit's `models/<name>` is GBs (code-1's
  `r0004-python-alice` 2.38 GB, its package 0.05 GB). waldo's `Inspect` checks every checkpoint
  file, so they can't go alone; the whole trained model goes once its submission is in, as only
  its export is read again (join-utils 26de169; its e2e assertion is unrun here).
- [ ] A soak on rung 0: `du` of each identity's home and the store stays flat over a day.

## The leak (2026-12-16): next, for waldo-join dev

The day's soak, `du` 2026-12-15 22:43 to 2026-12-16 21:49 (`~/.waldo/join/code-1-du.txt`), over
code-6's rounds 2-4 and the roll to code-7: the store (+0.14 GB), the relay's `packages/` (-0.97
GB) and the shared cache stayed flat, and join pruned each earlier round of code-6 (2.6-2.9 GB
each). But each identity's `models/` grew 0.8-0.9 GB and `work/` 0.16 GB: join never prunes an
ended segment whole. alice's `models/` still held code-3's final round (since ~2026-12-11),
code-4's and code-5's last two rounds, code-6's and diloco-1's final rounds, each a merge and six
units (~1 GB); `work/` held code-5's, code-6's and diloco-1's exports and fetched (1.3-2.5 GB
each). Every one of those segments has the relay's `ended.yaml`, in the runs repo and in alice's
`waldo-join-runs/`, so join-utils 8ffc1fb's whole-run prune isn't taking them.

- [ ] The fix, in join (join-utils): each pass prunes every ended segment, its rounds, exports and
  fetched, keeping only a merge a live segment's plan names as its base. No separate cleanup: the
  first pass on the fix clears what's there now (~6 GB of `models/` and 4-5 GB of `work/` an
  identity).
- [ ] Checked live: `du` before and after a segment roll, with no ended segment left in any
  identity's `models/` or `work/`.

## Open

- Whether to keep every round's merge in the store instead of each segment's final one (about
  4x the packages; they cost little at 20M).
