#!/usr/bin/env python3
"""code-programs v2: every v1 record (same prompts, programs and held-out rule, so v1's held-out prompts stay held out),
plus more hello world, printing a greeting to a name, and counting (1 to N four ways, A to B, and down from N to 1).

    python3 gen_code_programs_v2.py <out dir> [--check 1]
"""
import json
import os
import sys

import gen_code_programs as v1

BODIES = {
    "typescript": {
        "range": "  for (let i = @A@; i <= @B@; i++) {\n    console.log(i);\n  }",
        "down": "  for (let i = @N@; i >= 1; i--) {\n    console.log(i);\n  }",
    },
    "go": {
        "range": "\tfor i := @A@; i <= @B@; i++ {\n\t\tfmt.Println(i)\n\t}",
        "down": "\tfor i := @N@; i >= 1; i-- {\n\t\tfmt.Println(i)\n\t}",
    },
    "rust": {
        "range": '    for i in @A@..=@B@ {\n        println!("{}", i);\n    }',
        "down": '    for i in (1..=@N@).rev() {\n        println!("{}", i);\n    }',
    },
}
for lang in BODIES:
    BODIES[lang].update(v1.BODIES[lang])

HELLO = ("prints Hello, World!", "prints hello world", "says hello world", "says Hello, World!", "outputs Hello, World!",
         "displays Hello, World!", "prints the classic hello world message", "greets the world", "prints hello, world")
WHOLE = ("write a hello world program in {L}", "write hello world in {L}", "show me hello world in {L}",
         "write a {L} hello world program", "hello world in {L}")
COUNT = ("counts from 1 to {n}", "prints the numbers from 1 to {n}", "prints 1 through {n}", "prints every number from 1 to {n}")


def lines(values):
    return "".join(f"{i}\n" for i in values)


def tasks():
    """v2's added tasks: (category, task phrase, body kind, values, expected stdout, every opener or one)."""
    for phrase in HELLO:
        yield "hello-world", phrase, "print", {"TEXT": "Hello, World!"}, "Hello, World!\n", True
    for i, g in enumerate(v1.GREETINGS):
        for j, n in enumerate(v1.NAMES):
            yield "greet-name", f"prints {g}, {n}!", "print", {"TEXT": f"{g}, {n}!"}, f"{g}, {n}!\n", False
    for n in range(2, 100):
        for phrase in COUNT:
            yield "count", phrase.format(n=n), "count", {"N": n}, lines(range(1, n + 1)), False
    for i in range(150):
        a = v1.number("range-a", i, 0, 60)
        b = a + v1.number("range-b", i, 1, 40)
        yield "count-range", f"counts from {a} to {b}", "range", {"A": a, "B": b}, lines(range(a, b + 1)), False
    for n in range(2, 100):
        yield "count-down", f"counts down from {n} to 1", "down", {"N": n}, lines(range(n, 0, -1)), False


def records():
    seen = set()
    for row in v1.records():
        seen.add((row[0], row[3]))
        yield row
    for lang, spec in v1.LANGS.items():
        response = lambda program: f"```{spec['fence']}\n{program}\n```"
        hello = v1.wrap(lang, v1.BODIES[lang]["print"].replace("@TEXT@", "Hello, World!"))
        added = []
        for k, whole in enumerate(WHOLE):
            for name in spec["names"]:
                added.append(("hello-world", whole.format(L=name), hello, "Hello, World!\n"))
        for number_, (category, task, kind, values, expected, every) in enumerate(tasks()):
            body = BODIES[lang][kind]
            for key, value in values.items():
                body = body.replace(f"@{key}@", str(value))
            program = v1.wrap(lang, body)
            openers = list(enumerate(v1.OPENERS)) if every else [(number_ % 3, v1.OPENERS[number_ % 3])]
            for k, opener in openers:
                name = spec["names"][(number_ + k) % len(spec["names"])]
                added.append((category, opener.format(L=name, task=task), program, expected))
        for category, prompt, program, expected in added:
            if (lang, prompt) in seen:
                continue
            seen.add((lang, prompt))
            split = "evaluation" if v1.digest("held", lang, prompt)[0] % 10 == 3 else "train"
            yield lang, category, split, prompt, response(program), program, expected


def main():
    out = sys.argv[1]
    check = "--check" in sys.argv
    rows = list(records())
    counts, files = {}, {}
    for lang in v1.LANGS:
        for split in ("train", "evaluation"):
            os.makedirs(os.path.join(out, f"code-programs-{lang}-v2", split), exist_ok=True)
    for i, (lang, category, split, prompt, response, _, _) in enumerate(rows):
        key = (lang, split)
        if key not in files:
            files[key] = open(os.path.join(out, f"code-programs-{lang}-v2", split, "part-00000.jsonl"), "w")
        record = {"id": f"{lang}-{category}-{i:05d}", "category": category, "split": split, "prompt": prompt, "response": response,
                  "messages": [{"role": "user", "content": prompt}, {"role": "assistant", "content": response}]}
        files[key].write(json.dumps(record) + "\n")
        counts[key] = counts.get(key, 0) + 1
    for file in files.values():
        file.close()
    print(json.dumps({f"{lang} {split}": count for (lang, split), count in sorted(counts.items())}))
    if check:
        tested, failed = {(row[0], row[5]) for row in v1.records()}, 0  # v1's programs passed v1's check
        known = len(tested)
        for lang, category, _, _, _, program, expected in rows:
            if (lang, program) in tested:
                continue
            tested.add((lang, program))
            stdout, stderr = v1.run(lang, program)
            if stdout != expected:
                failed += 1
                print(f"FAIL {lang} {category}: {stderr.strip()[:200] or stdout[:200]!r}", flush=True)
        print(f"checked {len(tested) - known} new distinct programs, {failed} failed")
        sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
