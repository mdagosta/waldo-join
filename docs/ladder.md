# A training ladder, and its rung 0

_A record, moved from plans/ on 2026-12-16: what was designed, built or measured. What's still open is in plans.md._

Agreed with the user on 2026-12-06; rung 0's data changed to code/permissive on 2026-12-07.
Built 2026-12-07 ("Rung 0 as built", "Steps"); next, a soak of about a week with alice, bob and
carol on the one Mac.

## Why

The py-hello-live series has been rolling the same run file over the same small SFT set since
live-6. The model has nothing left to learn there, so its loss means nothing: it jitters around
0.0005, and one unit can spike it (live-31 round 2: +550%, from py-b alone, both replicas 0.008).
The soak has proved the plumbing. Now each segment should be doing real work toward a model.

## The goal

Narrow, focused coding models, not a foundation model and not gmk's general ladder. The
languages the user works in: **Python, TypeScript, Go, Rust, and HTML/CSS** (Tailwind and the
like). Qwen2.5-Coder is the distant reference, but it's not the target: we skip its 92
languages, 152K vocabulary, 32K context and other machinery.

## The ladder

Like gmk's `composes/README.md` in waldo main, but for a series: a rung is a capability with a
promotion gate fixed before training. Only a passing rung moves the series on.

| Rung | What | Gate |
|---|---|---|
| 0 | A code tokenizer, then one dense base pretrained on code/permissive, a unit per language (Python, TypeScript with web, Go, Rust) | held-out loss per language |
| later | More data: stack-v2-edu by language (plans.md), keep pretraining | same, better |
| later | Grow it (`waldo model grow`, branch model-growth 09ba0c4, once join accepts a grown base), keep pretraining | same, better |
| later | Fine-tuning per language (like python-programs) | executable checks, like `evaluate_python.py` |
| maybe | Per-language branches from the base; an MoE (Branch-Train-MiX style) once waldo has one | |

Decisions that follow:
- **The tokenizer is permanent.** Every later rung, grown model and branch inherits it. Train it
  once, on the whole mix, at 16K.
- **One general base first**, not separate per-language bases: small languages (Rust, web)
  borrow from the others, and join's per-round merge of language units already makes it.

### The series plan, as the user and the Mac see it (for an ADR 0006)

Today a roll copies the last run file, so a series is a treadmill. With a ladder:
- The signed series plan lists the rungs: for each, a run-file template (data, units, rounds) and
  a promotion gate (an evaluator and a threshold), plus a budget of segments.
- Segments roll within a rung as now, until its gate passes. If the budget runs out first, the
  series stops for the organizer.
- A passing rung's next segment is the next rung's template, based on the passing merge (or a
  grown or new model, as the rung says). Clients re-derive it as they do a roll today.
- Join's own `gates:` with `extra_rounds` stays the within-segment gate; the ladder is across
  segments.

Shape it as you see fit; this is the intent.

## Rung 0, sized

### Data: code/permissive, by language (rewritten 2026-12-07)

Rung 0 trains on `code/permissive` alone: the corpus the soak already uses, 5 shards, 1.16 GB,
one download that every identity shares. stack-v2-edu (62.9B tokens, 246 shards, 67.8 GB) waits
for a later rung; what it needs is in open question 3 and plans.md.

permissive is 200 repos at pinned commits, 2.1B cl100k tokens. **Each repo is tagged with one
language** in the manifest's `sources:` (40 Python, 31 Go, 30 TypeScript, 22 JavaScript, 15 Rust,
62 others), so a unit selects its language's repos by `sources.include`, exactly as py-hello's
units did: no join change.

Counted 2026-12-07 from the five shards, kept extensions only, cl100k tokens:

| Extension | Tokens |
|---|---:|
| `.go` | 174M |
| `.py` `.pyi` | 123M |
| `.ts` `.tsx` `.mts` | 115M |
| `.rs` | 96M |
| `.js` `.mjs` `.jsx` | 82M |
| `.md` | 72M |
| `.html` `.css` `.scss` `.vue` `.svelte` `.mdx` | 33M |
| `.toml` | 2M |
| **all kept extensions** | **about 700M** |

**A file filter, in the run file.** Without one a repo brings everything: Go's biggest repo,
headscale, is 145M tokens of which 144M are `.hujson` test data, and Python's repos carry 95M of
`.svg` and 30M of `.lock`. So the pre-training stage's `filter:` keeps only the extensions
above, on record metadata `source_path` (`<repo-dir>/<path>`, e.g.
`thealgorithms-python-003/strings/dna.py`). waldo matches it with path.Match, where `*` stops at
`/`, and paths run 1 to 15 directories deep, so each extension needs a glob per depth
(`*/*.py`, `*/*/*.py`, ... 15 of them): about 270 patterns. The stage filter applies to every
unit, and lives in the rung's run-file template in the series plan; a script writes the globs.

**Keep the flagged files.** waldo's assessment flags about two thirds of these tokens as
repetitive or boilerplate (only 230M are neither); those detectors were likely made for prose, and
code repeats by nature. Rung 0 keeps them: no `exclude:` on either flag.

Web (HTML, CSS, TSX, JSX, Vue, Svelte) isn't a unit of its own: 33M tokens, mostly in the TS and JS
repos (`tailwindlabs/tailwindcss`, `shadcn-ui/ui`), so it rides with the typescript unit. A
serious web rung needs a new fetch later.

### The model

About 20M parameters, a scaled-down cousin of Qwen2.5-Coder-0.5B's shape (deep and thin,
grouped-query attention, SwiGLU, tied embeddings):
- 384 wide, 8 layers, 6 query heads / 2 KV heads, SwiGLU about 1,024, tied embeddings
- 16,384-token byte-level BPE trained on the rung's own mix (code-m0 is old to the user; don't
  copy it blindly, though its BPE path may help)
- 1,024 context (longer context can be a later rung)

Why 20M: it trains about 1.5-2B tokens in a week on three identities, around 50-100 tokens per
parameter, and its rounds are short enough for many rolls and gate checks. 34M would see about
1B. The user can grow it later.

### The units, about 635M unique tokens

By the repo's language, with the file filter applied (cl100k; a 16K code tokenizer will count
more, perhaps 0.8-0.9B). The week's 1.5-2B tokens make about two passes.

| Unit | Repos | Tokens | Mostly |
|---|---:|---:|---|
| go | 31 | 194M | `.go`, `.md` |
| typescript | 53 (30 TS, 22 JS, 1 Vue) | 182M | `.ts`, `.tsx`, `.js`, `.html`, `.css`, `.md` |
| python | 40 | 145M | `.py`, `.md` |
| rust | 15 | 114M | `.rs`, `.toml`, `.md` |

The other 62 repos (C++, C, Java, PHP and so on) are left out; their files in kept extensions
come to about 62M. A unit's list of repos is long: the script that writes the globs writes the
units too, from permissive.yaml's `sources:`.

The units are uneven and that's fine: each trains the same steps per round, so the small ones
repeat their data more often. Measure each unit's tokens after the filter in the
first round; resize from there.

### Rounds and gate

- Long rounds: a few hours of training per unit between syncs (the soak's 5-minute units were for
  exercising the relay). claim_minutes well past a unit's time.
- Gate: held-out loss per language, threshold set from the first couple of rounds' curve.

### This Mac (the soak's limits)

- 64 GB, but swap is nearly full today (14.5 of 15 GB) and Colima may take 24 GB. Estimated
  training memory: about 2.5 GB per identity at micro-batch 8 × 1,024 with a 16K vocabulary,
  about 7-8 GB for three. Keep the micro-batch small and use gradient accumulation; measure the
  first round's footprint.
- Throughput is an estimate from October (about 2,500 tok/s per identity at throttle 0.12 for a
  34M model); today's thermostat runs the three at 0.03-0.07 each. The first round gives the real
  number; resize the mix from it.

## Open questions, answered

Answered 2026-12-07 from waldo main (4504189) and join-utils (PR #49, 1449434); file and line
references are to join-utils. Short version, after rung 0 moved to code/permissive: rung 0
needs one small join change in waldo (a tokenizer file beside the run file). Everything else is
there. stack-v2-edu, for a later rung, needs more (question 3).

1. **Replicas: yes, `replicas: 1`.** It's the default when a run omits it (`join/plan.go:136`),
   and the tests run it (`join_test.go:161`, `:199`). With one replica, `verify` accepts the
   one submission with nothing to compare it to (`work.go:525`), so a broken replica merges
   unchecked. That's fine for three trusted identities on one Mac, and it doubles progress.
   Keep the probe: its start and end losses are what the gate reads.

2. **code-m0's pilot fixes: in main, and join sets them itself.** `evaluation_seed`
   (3b71d0b) and `artifact_selection: final` (463d508) are in main, and `unitCompose` writes both
   into every unit's compose (`join/run.go:54`, `:57`): a unit holds out the same records every
   round, by its own seed, and publishes its last weights. `training.checkpoint-minutes` is in
   main too (8dae04a), so a long unit stopped by sleep or a restart resumes. Claims don't
   renew: one expires `claim_minutes` after it's written (`state.go:340`), and another identity
   may retake it. So set claim_minutes to about three times a unit's training at the
   thermostat's lowest level; a retaken unit costs a duplicate, not a wrong merge.

3. **Selecting shards.** Rung 0 doesn't need to: it reads all of permissive.yaml (not
   `code/permissive`, which also walks the 270 MB `linux-core/`), selects a unit's repos by
   `sources.include` and files by the stage filter (see "Data" above). What follows is for
   stack-v2-edu, at a later rung. What waldo does today:
   - A corpus target is a whole manifest. `BuildBOM` pins every shard of it and `Materialize`
     fetches them all (`corpus/bom.go:105`, `corpus/materialize.go:38`); record filters apply
     only after. `code/stack-v2-edu` is one manifest of 246 shards, 67.8 GB, and the default
     lookaside cache holds 20 GB (`config.go:269`).
   - Join keeps the stage's whole `corpora:` list for every unit and selects a unit's records
     by `filter.sources.include` (`join/run.go:84`). stack-v2-edu has one source
     (`common-pile/stackv2_edu_filtered`), so sources can't split it by language.

   So:
   - **A local index** (like the soak's `index-local`) with one manifest per unit's slice:
     `stack-v2-edu/python` (two Python shards), `typescript`, `javascript` (one shard), `go`,
     `rust`, `markdown`, each a copy of stack-v2-edu.yaml's header with only its chosen
     shards from `stack-v2-edu-shards-by-language.tsv` (same s3 urls and sha256s). Shards
     average 275 MB, so seven or eight shards come to about 2 GB on disk, under the cache's
     20 GB. Selecting by shard sidesteps the
     record's language field, which I haven't checked.
   - **Join: a unit names its corpora.** A waldo change: the unit's compose keeps only the
     stage corpora its unit names (with their own filters and weights), so a unit downloads
     and reads only its data; the bootstrap (`all`) keeps them all. Units that name sources
     work as now. The syntax is for ADR 0006 or the waldo PR.
   - **permissive by extension**: a `filter:` on metadata `source_path` works (`metadata:`
     takes path.Match globs, `record_filter.go:276`, `:352`), but `*` doesn't cross `/`; rung 0
     generates a glob per depth (see "Data"). A suffix match in waldo would shrink it.
   - **Or download all 67.8 GB once**, into one cache every identity shares. They share it
     already: one macOS user, so one `$TMPDIR/waldo-<uid>/cache`, and join copies the user's
     waldo config into each identity. But two defaults defeat it. `lookaside.cache.retain-completed`
     is off, so every training and probe deletes the shards it read when it's done
     (`PurgeUsed`, `lookaside/cache.go:326`), and the next unit downloads them again.
     `lookaside.cache.max-size` is 20 GB, so the cache evicts the oldest shards (by LRU). Set
     retain-completed on, max-size about 100 GB, and `lookaside.cache` somewhere that lasts
     (`~/.waldo/lookaside`, not `$TMPDIR`). Fetches are atomic (temp file, then rename), so
     three identities can share it safely; at worst two download the same shard at once.
     Still to measure: each use re-hashes every shard (about 68 GB per training and probe),
     and whether a unit with a filter reads through the other languages' shards. It doesn't
     split the units by language: join still can't. Splitting the index instead is parked in
     plans.md.

4. **Tokenizer: train it once with waldo, then pin the file.** waldo trains a byte-BPE from a
   compose's `architecture.tokenizer.training` (corpora, filter, sample_bytes, seed;
   `cli/tokenizer.go:179`) or `waldo model train-tokenizer`; a compose pins one with
   `tokenizer.artifact_path` or an inline `artifact:` (`model/recipe.go:538`). Its sample
   draws `corpus-balanced-shuffle-v1`, an equal share per corpus, and takes the first
   `sample_bytes` of that stream. With one corpus, permissive, that is its first shard or two:
   the shards run alphabetically by repo (3b1b/manim to flutter/flutter in the first), each a
   mix of languages, but not every repo. Steps:
   - Train it once on the Mac, outside join, on rung 0's own filter and repos, with
     `sample_bytes` large enough to reach all five shards (about 2.5 GB of kept text) if
     waldo's BPE trainer takes it; otherwise check the sample's mix by extension.
   - Commit the artifact JSON beside the run file in the runs repo.
   - **A join fix**: join writes each unit's compose under its work directory
     (`work.go:108`), so a relative `artifact_path` resolves there and fails. Resolve it
     against the run directory, as gates already do for their evaluation BOM. (Or inline the
     artifact, a few hundred KB of YAML in a run file people read and sign. No.)
   - Only the bootstrap reads `architecture`: every later round (and rung) starts from a base,
     whose package carries the tokenizer (`join/run.go:33`). So pinning it in rung 0's
     bootstrap pins it for the whole ladder, grown models included.

5. **What the ladder needs from waldo beyond join-utils:**
   - For rung 0: `artifact_path` from the run directory. One small waldo PR, after #49.
   - For stack-v2-edu later: a unit's own corpora, as above.
   - Per-language gates: join's `gates:` take one `heldout_loss_at_most` per stage. A gate per
     language belongs to the ladder (relay and waldo-join), read from the merge record's
     per-unit evidence (start loss, each replica's held-out loss), which is already there.
     Main's Found note applies: that is the units' loss, not the merged model's, so either
     the gate reads the units or the merge gets scored (`model train --evaluate-only`, in
     main since 53a27ca, can score the merge on each unit's held-out records).
   - `waldo model grow` (model-growth, 09ba0c4) isn't in main; only a later rung needs it.

## Rung 0 as built (2026-12-07)

Staged in this repo as the runs repo lays it out: `series/code.yaml` (the plan, unsigned) and
`series/code/base-20m/` (`run.yaml`, the template, and `tokenizer.json`).

- **Template**: the model above; one pre-training stage on `code/permissive` with the file filter
  (`make rung0`: 18 extensions × depths 1-15, 270 globs; the deepest kept file is at 15) and four
  units, 132 repos (go 30, python 37, rust 15, typescript 50; seven left out, dc7b990);
  `batch_size` 32 with `gradient_accumulation_steps` 4 (micro-batches of 8), learning rate 6e-4,
  warmup 32.
- **Rounds**: a segment is the bootstrap (16M tokens, the first segment only) and 4 pretraining
  rounds of 16M tokens (512 steps) per unit, the gate deciding the 4th; `replicas: 1` (three
  identities, four units), `closers: 3`, `claim_minutes: 480`. About a day a segment, if a unit
  trains at about 2,000 tokens/s; the first round says.
- **Gate**: `heldout_loss_at_most` 0.5 per unit, out of reach on purpose; set the real limits from
  the first segments' curves, as plan version 2.
- **Plan**: `early: 2`, `admit: anyone`, `mode: raw` with four code prompts, one rung with a
  budget of 40 rounds: 10 segments, 670M tokens per unit (2.7B in all), three or four passes over
  each unit's data, about a week if a round takes 4-5 hours.
- **Tokenizer**: `waldo/byte-bpe` `sha256:71232771…`, 16,384 entries, trained by a one-step
  compose's `tokenizer.training` (the CLI's `train-tokenizer` takes no filter) with rung 0's filter
  and repos, on all of it: 2.33 GB, each content once. 3.70 bytes a token, 630M tokens for the
  mix (r50k: 990M). About 15 minutes and 7 GB in the container, awake. Written as compact JSON,
  411 KB: nearly all of it the 16,125 merges.
- **waldo**: the plan stamps main's head, but rung 0 needs join-utils (the tokenizer beside the run
  file, the per-unit gate): every identity runs `waldo-join --waldo <a join-utils build>`. That
  stays so while the series is an experiment (the user, 2026-12-12): waldo's branches go to main
  only after the relay runs reliably in epiphyte (status.md, "The order").

## Plan version 2, for later (2026-12-07)

Decided when the series opens to people besides alice, bob and carol, from what the soak shows;
code-1 runs version 1 until then.
- **The gate**: real `heldout_loss_at_most` per unit, from the first segments' curves.
- **Provider**: `"provider": "series/code/provider.json"`. The file is staged, a copy of waldo's
  example, for the user to fill in; until a segment names it, every joiner uses that example.
- **Replicas**: rung 0 runs `replicas: 1`, so a unit merges with nothing to check it against
  (join's `work.go:525`), while ADR 0004 counts on a newcomer's units having an agreeing replica.
  `replicas: 2` needs no new code and doesn't stall with two or more identities running (join
  never gives one identity both copies, `state.go:475`), at twice the compute a round; or
  `tokens_per_round` halved to keep a segment about a day. Or replicate only when an identity
  outside the organizer's own is in, a relay rule readers re-derive (PROTOCOL 3).

## Steps

- [x] Answer the open questions above (2026-12-07).
- [x] ADR 0006: the ladder (docs/adr/0006-a-series-climbs-a-ladder.md, proposed 2026-12-07);
  budgets in rounds, not segments.
- [x] Build it in relay.py and waldo-join (bc7f49a).
- [x] On waldo's join-utils (PR #49): `artifact_path` from the run directory (884a73b);
  `heldout_loss_at_most` per unit (a1fd40e); the tokenizer sample takes repeated content once
  (829ccf4). The Mac runs them with `waldo-join --waldo`.
- [x] `make rung0` writes rung 0's units from permissive.yaml's sources and the stage's
  file-filter globs (21c89c5).
- [x] The code tokenizer, trained once on rung 0's whole mix (below).
- [x] Rung 0's run file and series plan, pinned for the user to sign (`make pin`, dc76c89);
  rehearsed: `relay.py start` on a scratch runs repo, and join-utils' `LoadRun` on the segment it
  wrote (every unit's compose loads; the gate reads per unit; the pin covers the tokenizer).
- [x] The week's soak on alice, bob and carol (code-1 to code-7, 2026-12-07 to 2026-12-16); the mix
  was resized to mixed units (docs/experiments/mixed-units.md). The gate (held-out loss at most 0.5) never
  passed, so a climb ran only in tests: a plan setting to change.
