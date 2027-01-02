# The fine-tuning recipe for rung 0's code bases

One fixed recipe, run the same way on any base of rung 0's shape, to measure how much pretraining buys: the same data,
stage, steps and seed each time, the model scored after every round on programs it never saw, each answer compiled,
run and its output compared. It is waldo's rung form (a compose, its data, the evaluator and score scripts, and this
README with the evidence) kept beside series/code/base-20m, so it can become the fine-tuning rung's template.

## Running it on a base

On the Mac, with `WALDO` the `--waldo` build and `WALDO_CONFIG` the baseline's home, which holds the base:

    make test                         # once: the checks build and run each language under sandbox-exec
    make finetune BASE=<model>        # or BASE=scratch: base-20m's shape at random init
    make finetune-table               # every base's rounds

Each round trains `compose.yaml` (two epochs) from the last round's model, round 1 from the base, as
`ft-<base>-r<nn>`; then `score.py` asks the model both prompt sets and scores the answers. Answers, rows and tallies
stay beside each round's compose in `~/.waldo-join/baseline/finetune/<base>/` (`WALDO_JOIN_HOME`, if set, for `~/.waldo-join`). Nine rounds by default (`ROUNDS=`), the total
coding-sft-1 to 3 trained; a pass cut short goes on with the same command, and more rounds can follow later. A round
whose training was cut short is finished with `$WALDO model continue <model>`, then the same command: it's never
trained twice. A better base should level off sooner: the rounds it takes are part of the measure.

`make finetune-score MODEL=<model>` scores any one model on both sets, a relay merge say, into
`~/.waldo-join/baseline/finetune/scores/`. `make finetune-table` shows, for each round, held-out passes,
hello-and-counting's, and `own`: how many held-out TypeScript, Go and Rust answers were written in their own language
(fenced as it, right or not).

`DATA=v1` trains v1's TypeScript, Go and Rust sets (`gen_code_programs.py`'s) in place of v2's, as coding-sft-1 to 3
did, with python-programs-v8 as before: rounds of their own, `ft-<base>-v1-r<nn>` in `<base>-v1/`. It's there because
the recipe on v2's sets, from coding-3's final merge, scored 22 of 124 where coding-sft-3 on the same base scored 84,
and answered Python to nearly every language: v1's sets tell whether v2's are why (finetune-v1-check, in plans.md on the
plans branch).

## The data

`compose.yaml` trains four sets, found in the index `FINETUNE_INDEX=` names (the Mac's waldito local index by default):

- `python-programs-v8`, from post-training-data;
- `code-programs-typescript-v2`, `-go-v2`, `-rust-v2`, written by `gen_code_programs_v2.py` (which holds
  `gen_code_programs.py`'s v1 records): hello world in many phrasings, greetings to names, counting four ways, a range
  and down, fibonacci, factorial, sums, string reversal. About 3,040 records a language; a tenth held out by a hash of
  the language and prompt, so v2 keeps v1's held-out prompts held out.

`make finetune-data` writes them again and runs each distinct program v2 added (`--check`, through `programs.py`;
`gen_code_programs.py --check 1` runs v1's), then
`handoff.py` wraps each training split as a manifest-backed directory for `waldo index ingest`: its manifest carries
the license evidence and pinned version (the generator's sha256) that `waldo model export` requires. The sets the Mac
indexed on 2026-12-24 are byte for byte what these write. The data is generated, not hand-written, and hasn't had a
person's review.

## The checks

`prompts/held-out.jsonl`: 124 prompts, 30 held-out programs a language and a hello world each. Its hello worlds were in
v1's training, not held out. `prompts/hello-and-counting.jsonl`: 105 held-out hello world and counting prompts in
TypeScript, Go and Rust, from v2. Each line has the prompt, its language and the reference program; `prompts/build.py`
made them from the Mac's prompt lists and the sets' held-out records.

A pass: the answer's first fence that names a language names the prompt's (`py`, `ts`, `golang` and `rs` count), and
run, its program prints exactly what the reference prints. `score.py` asks the model at temperature 0 and 200 tokens
(`waldo --json model chat --prompts`).

`programs.py` runs each program, the model's and the reference: Python with `python3 -I`, TypeScript with Node (which
strips the types), Go built then run, Rust with `rustc` (edition 2015, a debug build). Each gets an empty scratch
directory, a timeout over its whole process group, 1 MB of output and none of the user's environment. On Linux, Landlock
keeps it to reading the system, its toolchain's own files and the scratch directory, writing only there, and no TCP;
it starts at most 512 more processes, maps at most 4 GB privately, and whatever it leaves running is killed, in its
process group or not. On macOS, `sandbox-exec` runs it under a profile that denies whatever it doesn't allow: no
network or unix sockets, no reads but of the system, its toolchain and the scratch directory, no writes outside the
scratch directory, no devices but a few, no signals outside the sandbox, and only a few system services, so no Apple
Events (`osascript` can't drive another app); any file's name, size and dates are still readable. It starts at most 512
more processes, and its processes, followed by parent every 0.1 s, are stopped once they hold 4 GB and killed when it
ends; each of their threads is sent SIGXCPU after its timeout in CPU time. Should a language fail on macOS under the
profile, `make finetune-denials` shows what it was refused. Not covered: on Linux, signals to your other processes (an
answer can kill the scorer, or anything else of yours), unix sockets and UDP; other processes' command lines; and on
macOS, a process the following misses (orphaned before any look, as a fast double fork's grandchild, or forked during
the final kill): it runs on under the sandbox, SIGXCPU stops it only if it doesn't ignore it (Go programs do), and if
it writes into the scratch directory as that's removed, the scoring run can end.
It's for accidents, not a determined escape: run it on models you'd run anyway. A
language whose toolchain isn't installed is skipped, and said; where nothing confines the programs, `score.py` says so.

## The evidence

Found by hand on the Mac, 2026-12-23 and 24, as fine-tuning segments of the code series from coding-3's final merge
(2.892), each from the last one's final merge, three units of a third of the records, 3 rounds of 2 epochs a segment:

| | held-out (124) | hello-and-counting (105) |
|---|---|---|
| coding-3's final merge, Python-only fine-tuning | 0 | |
| coding-sft-1 (v1 data) | 28 | |
| coding-sft-2 | 67 | 5 |
| coding-sft-3 | 84 (Python 14, TypeScript 18, Go 26, Rust 26) | 17 |

`score.py` scores the Mac's answers from coding-sft-1 to 3 the same, prompt by prompt, on both sets: every score above.
