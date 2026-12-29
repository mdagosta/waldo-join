#!/usr/bin/env python3
"""Scores a model's answers to a prompt set: runs each answer's code block and compares its stdout with the reference
program's, both run by programs.py. The answer's first fence that names a language must name the prompt's (py, ts, golang
and rs count): an answer whose first fence names none is scored on its next.

    score.py <answers.jsonl> [--prompts <prompt set>] [--out <score.json>]
    score.py --model <model> [<answers.jsonl>] [--prompts ...] [--out ...]

A prompt set is JSON lines of "prompt", "language" and "reference", a fenced program (prompts/). Answers are what
`waldo --json model chat <model> --prompts` writes, given the prompts as JSON strings; --model asks the model so first,
at temperature 0 and 200 tokens, with $WALDO as waldo (WALDO_CONFIG names the home holding the model), and keeps them in
<answers.jsonl> (<model>.<prompt set>.answers.jsonl by default). A language whose toolchain isn't installed is skipped, and
said; a reference that doesn't run stops the scoring, as the set or the toolchain is broken. Where nothing confines the
programs beyond their directory, environment and limits (programs.confinement()), it says so first.
"""
import argparse
import json
import os
import re
import subprocess
import sys

import programs

HERE = os.path.dirname(os.path.abspath(__file__))
FENCE = re.compile(r"```(\w+)\n(.*?)(?:```|$)", re.S)
ALIASES = {"py": "python", "ts": "typescript", "golang": "go", "rs": "rust"}


def program(text, language):
    """The first fenced block of text whose fence names a language, if that's language."""
    match = FENCE.search(text)
    return match[2] if match and ALIASES.get(match[1], match[1]) == language else None


def ask(model, prompts, path):
    waldo = os.environ.get("WALDO", "waldo")
    with open(path, "w") as out:
        subprocess.run([waldo, "--json", "model", "chat", model, "--prompts", "--temperature", "0", "--max-tokens", "200"],
                       input="".join(json.dumps(record["prompt"]) + "\n" for record in prompts), stdout=out, text=True, check=True)


def score(prompts, answers):
    """Each prompt's row, and the tally by language: passed and scored."""
    rows, tally = [], {}
    for record in prompts:
        language = record["language"]
        if programs.toolchain(language) is None:
            rows.append(f"skip {language:10} (no toolchain) {record['prompt']}")
            continue
        reference = program(record["reference"], language)
        if reference is None:
            sys.exit(f"score: the reference for {record['prompt']!r} has no program fenced as {language}")
        expected = programs.run(language, reference)
        if expected is None:
            sys.exit(f"score: the reference program for {record['prompt']!r} didn't run: is {language}'s toolchain broken?")
        written = program(answers[record["prompt"]], language)
        ok = written is not None and (programs.run(language, written) or (None,))[0] == expected[0]
        passed, scored = tally.get(language, (0, 0))
        tally[language] = (passed + ok, scored + 1)
        rows.append(f"{'pass' if ok else 'FAIL'} {language:10} {'' if written is not None else '(fence) '}{record['prompt']}")
    return rows, tally


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("answers", nargs="?")
    parser.add_argument("--model")
    parser.add_argument("--prompts", default=os.path.join(HERE, "prompts", "held-out.jsonl"))
    parser.add_argument("--out", help="write the tally here as JSON")
    args = parser.parse_args()
    if not (args.model or args.answers):
        parser.error("give the answers, or --model to ask for them")
    with open(args.prompts) as file:
        prompts = [json.loads(line) for line in file if line.strip()]
    name = os.path.splitext(os.path.basename(args.prompts))[0]
    if args.model:
        args.answers = args.answers or f"{args.model}.{name}.answers.jsonl"
        ask(args.model, prompts, args.answers)
    if programs.confinement() is None:
        print("score: nothing confines the programs here beyond their directory, environment and limits (programs.py)", file=sys.stderr)
    answers = {}
    with open(args.answers) as file:
        for number, line in enumerate(file, 1):
            if line.strip():
                answer = json.loads(line)
                if "result" not in answer:
                    sys.exit(f"score: {args.answers} line {number} has no answer: {line.strip()[:200]}")
                answers[answer["prompt"]] = answer["result"]["text"]
    missing = [record["prompt"] for record in prompts if record["prompt"] not in answers]
    if missing:
        sys.exit(f"score: {args.answers} has no answer to {len(missing)} of {name}'s prompts, as {missing[0]!r}")
    rows, tally = score(prompts, answers)
    passed, scored = sum(p for p, _ in tally.values()), sum(s for _, s in tally.values())
    print("\n".join(rows))
    print(", ".join(f"{language} {p}/{s}" for language, (p, s) in tally.items()))
    print(f"{passed}/{scored}")
    if args.out:
        with open(args.out, "w") as file:
            json.dump({"prompts": name, "answers": os.path.basename(args.answers), "passed": passed, "scored": scored,
                       "languages": {language: {"passed": p, "scored": s} for language, (p, s) in tally.items()}}, file, indent=2)
            file.write("\n")


if __name__ == "__main__":
    main()
