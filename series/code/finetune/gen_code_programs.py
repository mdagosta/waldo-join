#!/usr/bin/env python3
"""Small whole programs in TypeScript, Go and Rust, as python-programs-v8's prompt and response records.

A quick fine-tuning set for rung 0's code bases (waldo-join plans.md, finetune-recipe), not yet reviewed: each language
gets the same tasks (hello world, greetings, names, counting, fibonacci, factorial, sums, string reversal) over
deterministic values, a tenth held out by hash. `--check 1` compiles and runs every distinct program once and
compares their output with what the task asks.

    python3 gen_code_programs.py <out dir> [--check 1]
"""
import hashlib
import json
import os
import sys

import programs

LANGS = {
    "typescript": {"names": ("typescript", "TypeScript", "ts"), "fence": "typescript", "ext": "ts"},
    "go": {"names": ("go", "Go", "golang"), "fence": "go", "ext": "go"},
    "rust": {"names": ("rust", "Rust"), "fence": "rust", "ext": "rs"},
}

# Each body is main's, with @X@ placeholders; wrap() puts it in a whole program.
BODIES = {
    "typescript": {
        "print": '  console.log("@TEXT@");',
        "count": "  for (let i = 1; i <= @N@; i++) {\n    console.log(i);\n  }",
        "fibonacci": "  let a = 0;\n  let b = 1;\n  for (let i = 0; i < @N@; i++) {\n    console.log(a);\n    [a, b] = [b, a + b];\n  }",
        "factorial": "  let result = 1;\n  for (let i = 2; i <= @N@; i++) {\n    result *= i;\n  }\n  console.log(result);",
        "sum": "  const a: number = @A@;\n  const b: number = @B@;\n  console.log(a + b);",
        "reverse": '  const s: string = "@S@";\n  console.log(s.split("").reverse().join(""));',
    },
    "go": {
        "print": '\tfmt.Println("@TEXT@")',
        "count": "\tfor i := 1; i <= @N@; i++ {\n\t\tfmt.Println(i)\n\t}",
        "fibonacci": "\ta, b := 0, 1\n\tfor i := 0; i < @N@; i++ {\n\t\tfmt.Println(a)\n\t\ta, b = b, a+b\n\t}",
        "factorial": "\tresult := 1\n\tfor i := 2; i <= @N@; i++ {\n\t\tresult *= i\n\t}\n\tfmt.Println(result)",
        "sum": "\ta, b := @A@, @B@\n\tfmt.Println(a + b)",
        "reverse": '\ts := []rune("@S@")\n\tfor i, j := 0, len(s)-1; i < j; i, j = i+1, j-1 {\n\t\ts[i], s[j] = s[j], s[i]\n\t}\n\tfmt.Println(string(s))',
    },
    "rust": {
        "print": '    println!("@TEXT@");',
        "count": '    for i in 1..=@N@ {\n        println!("{}", i);\n    }',
        "fibonacci": '    let (mut a, mut b): (u64, u64) = (0, 1);\n    for _ in 0..@N@ {\n        println!("{}", a);\n        let next = a + b;\n        a = b;\n        b = next;\n    }',
        "factorial": '    let mut result: u64 = 1;\n    for i in 2..=@N@ {\n        result *= i;\n    }\n    println!("{}", result);',
        "sum": '    let a: i64 = @A@;\n    let b: i64 = @B@;\n    println!("{}", a + b);',
        "reverse": '    let s = "@S@";\n    let reversed: String = s.chars().rev().collect();\n    println!("{}", reversed);',
    },
}


def wrap(lang, body):
    if lang == "typescript":
        return f"function main(): void {{\n{body}\n}}\n\nmain();"
    if lang == "go":
        return f'package main\n\nimport "fmt"\n\nfunc main() {{\n{body}\n}}'
    return f"fn main() {{\n{body}\n}}"


def digest(*parts):
    return hashlib.sha256("-".join(map(str, parts)).encode()).digest()


def number(label, index, low, high):
    return low + int.from_bytes(digest(label, index)[:4], "big") % (high - low + 1)


def word(index):
    data = digest("string", index)
    return "".join(chr(ord("a") + byte % 26) for byte in data[1:1 + 3 + data[0] % 8])


NAMES = ("Alice", "Bob", "Carol", "David", "Emma", "Frank", "Grace", "Henry", "Isabel", "Jack", "Karen", "Liam",
         "Mia", "Noah", "Olivia", "Peter", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Victor", "Wendy", "Xavier")
GREETINGS = ("Hello", "Goodbye", "Hi", "Howdy", "Hey", "Welcome", "Farewell", "Greetings", "Bye", "Aloha",
             "Hola", "Bonjour", "Ciao", "Cheers", "Hiya", "Good morning", "Good night", "Good evening")
OPENERS = ("write a {L} program that {task}", "write a {L} program with a main function that {task}",
           "write {L} code that {task}")


def tasks():
    """(category, task phrase, body kind, values, expected stdout)."""
    yield "hello-world", "prints Hello, World!", "print", {"TEXT": "Hello, World!"}, "Hello, World!\n"
    yield "hello-world", "prints hello world", "print", {"TEXT": "Hello, World!"}, "Hello, World!\n"
    for g in GREETINGS:
        yield "greet-world", f"prints {g} world", "print", {"TEXT": f"{g}, World!"}, f"{g}, World!\n"
    for n in NAMES:
        yield "hello-name", f"greets {n}", "print", {"TEXT": f"Hello, {n}!"}, f"Hello, {n}!\n"
    for n in sorted({number("count", i, 2, 99) for i in range(120)}):
        yield "count", f"counts from 1 to {n}", "count", {"N": n}, "".join(f"{i}\n" for i in range(1, n + 1))
    for n in range(2, 41):
        a, b, out = 0, 1, []
        for _ in range(n):
            out.append(f"{a}\n")
            a, b = b, a + b
        yield "fibonacci", f"prints the first {n} fibonacci numbers", "fibonacci", {"N": n}, "".join(out)
    for n in range(2, 19):
        f = 1
        for i in range(2, n + 1):
            f *= i
        yield "factorial", f"prints the factorial of {n}", "factorial", {"N": n}, f"{f}\n"
    for i in range(300):
        a, b = number("sum-a", i, 2, 99999), number("sum-b", i, 2, 99999)
        yield "sum", f"prints the sum of {a} and {b}", "sum", {"A": a, "B": b}, f"{a + b}\n"
    for s in sorted({word(i) for i in range(300)}):
        yield "reverse", f"reverses the string {s}", "reverse", {"S": s}, f"{s[::-1]}\n"


def records():
    for lang, spec in LANGS.items():
        for number_, (category, task, kind, values, expected) in enumerate(tasks()):
            body = BODIES[lang][kind]
            for key, value in values.items():
                body = body.replace(f"@{key}@", str(value))
            program = wrap(lang, body)
            for k, opener in enumerate(OPENERS):
                name = spec["names"][(number_ + k) % len(spec["names"])]
                prompt = opener.format(L=name, task=task)
                response = f"```{spec['fence']}\n{program}\n```"
                split = "evaluation" if digest("held", lang, prompt)[0] % 10 == 3 else "train"
                yield lang, category, split, prompt, response, program, expected


def run(lang, program):
    """Its stdout and stderr, run as the scorer runs an answer (programs.py)."""
    return programs.run(lang, program + "\n", timeout=120) or ("", "didn't build, failed or ran too long")


def main():
    out = sys.argv[1]
    check = int(sys.argv[sys.argv.index("--check") + 1]) if "--check" in sys.argv else 0
    rows = list(records())
    counts = {}
    for lang in LANGS:
        for split in ("train", "evaluation"):
            os.makedirs(os.path.join(out, f"code-programs-{lang}-v1", split), exist_ok=True)
    files = {}
    for i, (lang, category, split, prompt, response, _, _) in enumerate(rows):
        key = (lang, split)
        if key not in files:
            files[key] = open(os.path.join(out, f"code-programs-{lang}-v1", split, "part-00000.jsonl"), "w")
        record = {"id": f"{lang}-{category}-{i:05d}", "category": category, "split": split, "prompt": prompt,
                  "response": response, "messages": [{"role": "user", "content": prompt}, {"role": "assistant", "content": response}]}
        files[key].write(json.dumps(record) + "\n")
        counts[key] = counts.get(key, 0) + 1
    for file in files.values():
        file.close()
    print(json.dumps({f"{lang} {split}": count for (lang, split), count in sorted(counts.items())}))
    if check:
        seen, failed = set(), 0
        for lang, category, _, _, _, program, expected in rows:
            if (lang, program) in seen:
                continue
            seen.add((lang, program))
            stdout, stderr = run(lang, program)
            if stdout != expected:
                failed += 1
                print(f"FAIL {lang} {category}: {stderr.strip()[:200] or stdout[:200]!r}", flush=True)
        print(f"checked {len(seen)} distinct programs, {failed} failed")
        sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
