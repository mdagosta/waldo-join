#!/usr/bin/env python3
"""Wraps each generated set's train split as a manifest-backed corpus directory (waldo docs/INGESTION-MANIFEST.md), so its
index manifest carries the license evidence and pinned version that waldo model export requires.

    python3 handoff.py <data dir> <handoff dir> [v1|v2]
"""
import hashlib
import json
import os
import shutil
import sys

LANGS = {"typescript": "TypeScript", "go": "Go", "rust": "Rust"}
HERE = os.path.dirname(os.path.abspath(__file__))


def sha256(path):
    with open(path, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()


def main():
    data, out = sys.argv[1], sys.argv[2]
    version = sys.argv[3] if len(sys.argv) > 3 else "v1"
    script = "gen_code_programs.py" if version == "v1" else f"gen_code_programs_{version}.py"
    generator = sha256(os.path.join(HERE, script))
    for lang, name in LANGS.items():
        corpus = f"code-programs-{lang}-{version}"
        target = os.path.join(out, corpus)
        os.makedirs(target, exist_ok=True)
        raw = os.path.join(target, "train.jsonl")
        shutil.copyfile(os.path.join(data, corpus, "train", "part-00000.jsonl"), raw)
        digest, size = sha256(raw), os.path.getsize(raw)
        tree = hashlib.sha256(f"{digest}\t{size}\ttrain.jsonl\n".encode()).hexdigest()
        manifest = {
            "kind": "waldo-corpus-directory",
            "schema": 1,
            "corpus": {
                "id": corpus,
                "title": f"Code Programs {name} {version}",
                "description": f"Deterministic prompt and response pairs for small whole {name} programs (hello world, greetings, "
                               "counting, fibonacci, factorial, sums, string reversal), every program compiled and run against the "
                               "output its prompt asks. A quick, unreviewed, local-only fine-tuning set for rung 0's code bases.",
            },
            "source": {
                "id": corpus,
                "license": "Apache-2.0",
                "source": {
                    "name": f"Code Programs {name} {version}",
                    "url": "file://" + os.path.join(HERE, script),
                    "version": generator,
                    "category": "synthetic",
                    "content": {"languages": ["en"], "programming_languages": [name]},
                    "license_evidence": {"declaration": "Apache License 2.0, as the OpenWALDO project's post-training data; "
                                                        "generated locally by a project script."},
                    "acquisition": {
                        "basis": "OpenWALDO project-authored, AI-assisted training material generated deterministically by a local script.",
                        "synthetic": {
                            "model": "Anthropic Claude (claude-opus-5-5)",
                            "version": "2026-12-23",
                            "description": "Claude wrote the deterministic generator; the generator compiles and runs every program "
                                           "and compares its output; the data has not had human review.",
                        },
                    },
                },
                "input": {"format": "jsonl", "type": "chat-messages",
                          "messages": {"role": "messages[].role", "content": "messages[].content"}, "fields": {"id": "id"}},
            },
            "fetcher": {"name": "gen_code_programs.py", "retrieved_at": "2026-12-23T00:00:00Z"},
            "raw": {"file_count": 1, "byte_count": size, "tree_sha256": tree},
        }
        with open(os.path.join(target, "manifest.json"), "w") as file:
            json.dump(manifest, file, indent=2)
        print(target)


if __name__ == "__main__":
    main()
