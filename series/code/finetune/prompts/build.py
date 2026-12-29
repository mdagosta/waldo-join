#!/usr/bin/env python3
"""Builds a prompt set for score.py from a list of prompts (JSON strings, one a line) and the held-out records that hold
their reference programs: each prompt with its language, named as the Mac's first scorer named it, and its reference.
A hello world in no held-out split gets the plain hello world program, as that scorer expected "Hello, World!".

    build.py <prompt list> <held-out records.jsonl>... > <prompt set>
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gen_code_programs as v1  # noqa: E402

LANG = (("typescript", "typescript"), (" ts ", "typescript"), ("golang", "go"), ("go ", "go"), ("rust", "rust"), ("python", "python"))
FENCE = {"python": "python", **{language: spec["fence"] for language, spec in v1.LANGS.items()}}


def language(prompt):
    lowered = " " + prompt.lower() + " "
    return next(found for word, found in LANG if word in lowered)


def hello(language):
    body = 'print("Hello, World!")' if language == "python" else \
        v1.wrap(language, v1.BODIES[language]["print"].replace("@TEXT@", "Hello, World!"))
    return f"```{FENCE[language]}\n{body}\n```"


def main():
    references = {}
    for path in sys.argv[2:]:
        with open(path) as file:
            for record in map(json.loads, file):
                references[record["prompt"]] = record["response"]
    with open(sys.argv[1]) as file:
        for prompt in (json.loads(line) for line in file if line.strip()):
            found = language(prompt)
            if prompt in references:
                reference = references[prompt]
            elif "Hello, World!" in prompt:
                reference = hello(found)
            else:
                sys.exit(f"build: no reference for {prompt!r}")
            print(json.dumps({"prompt": prompt, "language": found, "reference": reference}))


if __name__ == "__main__":
    main()
