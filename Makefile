.PHONY: test rung0 repo-tokens pin yardstick idle slices slices-composes slices-train slices-merge slices-score slices-table drift \
	tabs sleeps du heads load flaky ledger finetune finetune-score finetune-table finetune-data

PYTHON = uv run --no-project --with pyyaml==6.0.2 python
INDEX ?= ../waldo-index
PLAN ?= series/code.yaml
# waldo-join's home, beside waldo's ~/.waldo, not in it: the baseline's runs go in it, as waldo-join's own files do.
WALDO_JOIN_HOME := $(or $(WALDO_JOIN_HOME),$(HOME)/.waldo-join)

# The relay needs PyYAML; the helper and the tests are standard library only.
test:
	$(PYTHON) -m unittest discover -s tests -v

# A flaky test: `make test` up to TIMES times, stopping at the first that fails, its output in FLAKY_LOG; then
# grep -B2 -A25 '^FAIL\|^ERROR' on it.
TIMES ?= 20
FLAKY_LOG ?= $(or $(TMPDIR),/tmp)/waldo-join-flaky.log
flaky:
	@for time in $$(seq $(TIMES)); do \
		$(MAKE) -s test > $(FLAKY_LOG) 2>&1 || { echo "make test failed on run $$time of $(TIMES): $(FLAKY_LOG)"; exit 1; }; \
		echo "run $$time passed"; \
	done; echo "all $(TIMES) runs passed"

# The relay at N identities, without GPUs: a series rolled to N at two replicas and one round posted to a local relay,
# measured as JSON (docs/experiments/relay-at-500.md). Minutes at 500, so not in `make test`; tests/test_load.py runs N=7.
N ?= 500
load:
	$(PYTHON) tools/load.py $(N)

# Rung 0's units (repos by language, or MIXED=N units of every language, dealt by each repo's
# tokens in TOKENS) and file filter (globs by extension and depth), from code/permissive's manifest
# into the rung's template (docs/ladder.md, "Rung 0, sized"; docs/experiments/mixed-units.md).
TOKENS ?= data/repo-tokens.json
rung0:
	$(PYTHON) tools/rung0.py $(INDEX)/code/permissive/permissive.yaml series/code/base-20m/run.yaml $(if $(MIXED),--mixed $(MIXED) --tokens $(TOKENS))

# Each repo's kept tokens, for MIXED: SHARDS names code/permissive's shard files (the manifest's five).
repo-tokens:
	uv run --no-project --with pyarrow python tools/repo_tokens.py $(TOKENS) $(SHARDS)

# Pin a series plan's rungs to their templates and files by sha256; then raise its version and sign it.
pin:
	python3 tools/pin.py $(PLAN)

# Every run's decided rounds with their scores, times and experiments, from a clone of the runs repo (docs/results.md):
# make ledger RUNS=<clone> [ARGS='--best', '--against <arm>', '--csv' or '--json']
ledger:
	$(PYTHON) tools/ledger.py $(RUNS) $(ARGS)

# Score a merge on code-2 round 0's held-out records (docs/experiments/mixed-units.md), as join's closers score: copy it into
# the baseline's home first, and name that home: WALDO_CONFIG=~/.waldo-join/baseline/waldo-config.json make yardstick MODEL=<merge>
# RECORD=<runs clone> also writes its score file there (docs/results.md); RUN= and ROUND= for a model that isn't a run's merge,
# EXPERIMENT= for a hand model, on no run.
yardstick:
	python3 tools/yardstick.py $(MODEL) $(if $(RECORD),--record $(RECORD)) $(if $(RUN),--run $(RUN)) $(if $(ROUND),--round $(ROUND)) $(if $(EXPERIMENT),--experiment $(EXPERIMENT))

# Each identity's idle time in a segment's rounds (plans.md), from a runs repo clone,
# pulled first: make idle RUNS=<runs clone> SEGMENTS="code-3 code-4"
idle:
	$(PYTHON) tools/idle.py $(addprefix $(RUNS)/runs/,$(SEGMENTS))

# Many slices (docs/experiments/many-slices.md): two pools of 12 units from code-4's final merge, merged in subsets of 4, 8 and 12.
# `make slices` deals the pools from code/permissive's manifest (done in the container; the dealing is committed).
# On the Mac, with WALDO the --waldo build and WALDO_CONFIG the baseline's home, in order:
#   make slices-composes SWEEP=~/.waldo-join/baseline/sweep/<any of the sweep's composes>  (names the base and code-5's units)
#   make slices-train POOL=language   (12 units, ~10 h; POOL=mixed for its 6 new ones; no POOL for both)
#   make slices-merge                 (each subset whose units are trained: the plain mean and the outer step)
#   make slices-score                 (the yardstick on each merge and each unit)
#   make slices-table
# Each skips what's done (SLICES/done), so a pass cut short goes on with the same command.
SLICES ?= $(WALDO_JOIN_HOME)/baseline/slices
slices:
	$(PYTHON) tools/slices.py pools $(INDEX)/code/permissive/permissive.yaml series/code/base-20m/run.yaml --tokens $(TOKENS) > data/many-slices/pools.json

slices-composes:
	$(PYTHON) tools/slices.py composes data/many-slices/pools.json series/code/base-20m/run.yaml $(SWEEP) $(SLICES)

slices-train:
	$(PYTHON) tools/slices.py train $(SLICES) $(if $(POOL),--pool $(POOL))

slices-merge:
	$(PYTHON) tools/slices.py merge $(SLICES)

slices-score:
	$(PYTHON) tools/slices.py score $(SLICES)

slices-table:
	$(PYTHON) tools/slices.py table $(SLICES)

# Drift or the restart (docs/experiments/outer-step-experiment.md, under "Its result"): one of code-5's round-0 units trained again
# from the same base by its own seeds at 32, 85 and 170 steps, scored beside itself at 341; ~45 minutes, one GPU. On the
# Mac, as for the slices: make drift SWEEP=~/.waldo-join/baseline/sweep/<any of the sweep's composes> [UNIT=mix-1]
DRIFT ?= $(WALDO_JOIN_HOME)/baseline/drift
drift:
	$(PYTHON) tools/slices.py drift series/code/base-20m/run.yaml $(SWEEP) $(DRIFT) --unit $(or $(UNIT),mix-1)
	$(PYTHON) tools/slices.py train $(DRIFT)
	$(PYTHON) tools/slices.py score $(DRIFT)
	$(PYTHON) tools/slices.py table $(DRIFT)

# The fine-tuning recipe (series/code/finetune/README.md). On the Mac, with WALDO the --waldo build and WALDO_CONFIG the
# baseline's home, which holds the base: make finetune BASE=<model, or scratch for random init> [ROUNDS=9], round after
# round, each scored on the held-out and hello-and-counting prompts; a pass cut short goes on with the same command.
# FINETUNE_INDEX names the index holding the data sets, if not waldito's local one. DATA=v1 trains coding-sft-1 to 3's
# TypeScript, Go and Rust sets in place of v2's, as rounds of their own (<base>-v1). make finetune-table: every base's
# rounds. make finetune-score MODEL=<model>: one model on both sets, in FINETUNE/scores. make finetune-data: the
# TypeScript, Go and Rust sets again, each program v2 added run, and their manifest-backed directories, in FINETUNE_DATA.
FINETUNE ?= $(WALDO_JOIN_HOME)/baseline/finetune
FINETUNE_DATA ?= $(WALDO_JOIN_HOME)/baseline/finetune-data
ROUNDS ?= 9
finetune:
	$(PYTHON) series/code/finetune/finetune.py train $(BASE) --rounds $(ROUNDS) --dir $(FINETUNE) $(if $(FINETUNE_INDEX),--index $(FINETUNE_INDEX)) $(if $(DATA),--data $(DATA))

finetune-table:
	$(PYTHON) series/code/finetune/finetune.py table --dir $(FINETUNE)

finetune-score:
	$(PYTHON) series/code/finetune/finetune.py score $(MODEL) --dir $(FINETUNE)

# On the Mac: what sandbox-exec refused the last 10 minutes, as when a language fails `make test` under programs.py's profile.
finetune-denials:
	log show --last 10m --style compact --predicate 'sender == "Sandbox"'

finetune-data:
	$(PYTHON) series/code/finetune/gen_code_programs_v2.py $(FINETUNE_DATA)/data --check 1
	$(PYTHON) series/code/finetune/handoff.py $(FINETUNE_DATA)/data $(FINETUNE_DATA)/handoff v2

# The Mac's read-only checks, tools/look.sh (plans.md, "look"): each tab's last two lines and the relay log's; sleep and wake
# since a time today (make sleeps SINCE=09:00); a file's headings (make heads FILE=plans.md). du alone writes: its
# reading, appended to code-1-du.txt in WALDO_JOIN_HOME under the time and what's happening (make du NOTE="after the roll").
# The variables reach it as text, never as shell or make: taken unexpanded, and read from the environment.
override SINCE := $(value SINCE)
override NOTE := $(value NOTE)
override FILE := $(value FILE)
export SINCE NOTE FILE
tabs:
	@tools/look.sh tabs
sleeps:
	@tools/look.sh sleeps "$$SINCE"
du:
	@tools/look.sh du "$$NOTE"
heads:
	@tools/look.sh heads "$$FILE"
