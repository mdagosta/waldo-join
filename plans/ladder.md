# A training ladder, and its rung 0

Agreed with the user on 2026-12-06. Nothing here is built yet; it is to be built and then soaked for
about a week with alice, bob and carol on the one Mac.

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
| 0 | A code tokenizer, then one dense base pretrained on all five languages, a unit per language | held-out loss per language |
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

### Data (counted 2026-12-06 from the index)

`code/stack-v2-edu`: 246 shards, 62.9B cl100k tokens. **Every shard holds exactly one language**
(its records come from one `stack-edu-<language>-NNNN.json.gz`), so a unit can select whole
shards. Per-shard language, tokens and sha256 for all 246:
`plans/stack-v2-edu-shards-by-language.tsv`.

| Language | stack-v2-edu | code/permissive (by file extension) |
|---|---:|---:|
| Python | 8.84B (36 shards) | 123M |
| JavaScript | 9.94B (41) | 74M |
| TypeScript | 2.58B (11) | 96M `.ts`, 18M `.tsx` |
| Go | 3.32B (11) | 174M |
| Rust | 0.98B (3) | 96M |
| Markdown | 5.23B (28) | 72M |
| HTML/CSS/JSX/Vue/Svelte | none | about 50M (`.html` 23M, `.tsx` 18M, `.mdx` 3.7M, `.css` 3.5M, `.jsx` 2.6M, `.vue` and `.svelte` 1.1M each) |

stack-v2-edu has no HTML or CSS; `code/stack-v2-html` is text extracted from HTML, not markup.
permissive's web files include `tailwindlabs/tailwindcss` and `shadcn-ui/ui`. Enough for rung 0;
a serious web rung needs a new fetch later. permissive records carry `meta.source_path`, so its
units can filter by extension.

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

### The mix, about 1B unique tokens

| Unit | Share | Tokens | From |
|---|---:|---:|---|
| python | 30% | 300M | stack-v2-edu Python shards (two cover it) |
| typescript | 25% | 250M | stack-v2-edu TypeScript, some JavaScript |
| go | 15% | 150M | stack-v2-edu Go |
| rust | 15% | 150M | stack-v2-edu Rust (+ permissive `.rs`) |
| web | 5% | 50M | permissive HTML/CSS/TSX/JSX/Vue/Svelte, about one pass |
| docs | 10% | 100M | stack-v2-edu Markdown |

Each unit reads a few shards, so each identity downloads a few GB, not 68 GB.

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

## Open questions

1. **Replicas.** Every unit trains twice today (`3/6 trained`). With three trusted identities on
   one Mac, can a run say one replica per unit? That doubles progress.
2. **code-m0's pilot fixes**: are they in waldo main? Claim time past a unit's time, `artifact_selection:
   final`, a held-out `evaluation_seed` apart from the shuffle seed. Without them a long pretrain
   round hits the same bugs again.
3. **Selecting shards**: how a unit names "these stack-v2-edu shards" (by sha, or a record filter
   on `meta.programming_language`), and permissive by `source_path` extension.
4. **Tokenizer training in join**: run once, before rung 0's first round, and pinned for every
   later rung.
5. Anything in waldo the ladder needs that isn't on `join-utils` (PR #49) yet.

## Steps

- [ ] Answer the open questions above.
- [ ] ADR 0006: the ladder (series plan with rungs, gates, a segment budget).
- [ ] Build it in relay.py and waldo-join.
- [ ] The code tokenizer, trained once on rung 0's mix.
- [ ] Rung 0's run file and series plan, for the user to sign.
- [ ] The week's soak on alice, bob and carol; resize the mix from the first round's throughput.
