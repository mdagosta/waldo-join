#!/usr/bin/env python3
"""Writes rung 0's units and file filter into its run-file template, from code/permissive's manifest.

  rung0.py <permissive.yaml> <run.yaml> [--mixed N --tokens repo-tokens.json] [--depth N] [--extension .py ...]

A unit is a language's repos, by each repo's language in the manifest's sources; repos in other
languages are left out. With --mixed, N units mix-1 to mix-N each take a share of every language:
each language's repos, largest first by their kept tokens, go to the unit holding the fewest
tokens of that language, ties to the unit with the fewest in all (docs/experiments/mixed-units.md). The
filter keeps files by extension, on record metadata source_path
(<repo-dir>/<path>): waldo matches it with path.Match, whose * stops at a slash, so each extension
needs a glob per depth. Each part goes between a line ending `# make rung0: <part>` and the next
`# make rung0: end`; the rest of the template is left as it is.
"""
import argparse
import json
import re

import yaml

UNITS = {"Python": "python", "TypeScript": "typescript", "JavaScript": "typescript", "Vue": "typescript", "Go": "go", "Rust": "rust"}
# Not worth learning from: offensive or gray-area tools, and guides mostly in prose.
LEFT_OUT = {"kgretzky/evilginx2", "Z4nzu/hackingtool", "javascript-obfuscator/javascript-obfuscator",
            "sherlock-project/sherlock", "lyswhut/lx-music-desktop", "Snailclimb/JavaGuide", "d2l-ai/d2l-zh"}
EXTENSIONS = [".py", ".pyi", ".ts", ".tsx", ".mts", ".js", ".mjs", ".jsx", ".go", ".rs", ".html", ".css", ".scss", ".vue",
              ".svelte", ".md", ".mdx", ".toml"]
DEPTH = 15  # the deepest kept file in permissive's shards is 15 directories under its repo's (2026-12-07)
WIDTH = 100


def flow(items, indent):
    lines, line = [], ""
    for item in items:
        piece = f"{item}, "
        if line and len(indent) + len(line) + len(piece) > WIDTH:
            lines.append(line.rstrip())
            line = ""
        line += piece
    lines.append(line.rstrip(", "))
    return f"{indent}[" + f"\n{indent} ".join(lines) + "]"


def units(manifest):
    chosen = {}
    for source in manifest["sources"]:
        unit = UNITS.get(((source.get("content") or {}).get("programming_languages") or [None])[0])
        if unit and source["name"] not in LEFT_OUT:
            chosen.setdefault(unit, []).append(source["name"])
    return {unit: sorted(repos, key=str.lower) for unit, repos in sorted(chosen.items())}


def mixed(chosen, tokens, count):
    dealt, total = {f"mix-{number}": [] for number in range(1, count + 1)}, {f"mix-{number}": 0 for number in range(1, count + 1)}
    for repos in chosen.values():
        missing = [repo for repo in repos if repo not in tokens]
        if missing:
            raise SystemExit(f"rung0: no token count for {', '.join(missing)}")
        held = dict.fromkeys(dealt, 0)
        for repo in sorted(repos, key=lambda repo: (-tokens[repo], repo.lower())):
            unit = min(dealt, key=lambda unit: (held[unit], total[unit], unit))
            dealt[unit].append(repo)
            held[unit] += tokens[repo]
            total[unit] += tokens[repo]
    return {unit: sorted(repos, key=str.lower) for unit, repos in dealt.items()}


def written(template, parts):
    out, lines, index = [], template.splitlines(keepends=True), 0
    while index < len(lines):
        out.append(lines[index])
        marked = re.search(r"# make rung0: (\w+)\s*$", lines[index])
        index += 1
        if not marked or marked.group(1) == "end":
            continue
        indent = " " * (len(lines[index - 1]) - len(lines[index - 1].lstrip()) + 2)
        while not lines[index].rstrip().endswith("# make rung0: end"):
            index += 1
        out.append(parts[marked.group(1)](indent) + "\n")
    return "".join(out)


def main():
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("manifest")
    arguments.add_argument("template")
    arguments.add_argument("--mixed", type=int, metavar="N")
    arguments.add_argument("--tokens", help="each repo's kept tokens, by name (JSON); --mixed deals by them")
    arguments.add_argument("--depth", type=int, default=DEPTH)
    arguments.add_argument("--extension", action="append")
    options = arguments.parse_args()
    if options.mixed and not options.tokens:
        arguments.error("--mixed deals by each repo's tokens: give --tokens")
    with open(options.manifest) as file:
        chosen = units(yaml.safe_load(file))
    if options.mixed:
        with open(options.tokens) as file:
            chosen = mixed(chosen, json.load(file)["tokens"], options.mixed)
    globs = [f'"{"*/" * depth}*{extension}"' for extension in options.extension or EXTENSIONS for depth in range(1, options.depth + 1)]
    parts = {"units": lambda indent: "\n".join(f"{indent}{unit}:\n{flow(repos, indent + '  ')}" for unit, repos in chosen.items()),
             "globs": lambda indent: flow(globs, indent)}
    with open(options.template) as file:
        text = written(file.read(), parts)
    with open(options.template, "w") as file:
        file.write(text)


if __name__ == "__main__":
    main()
