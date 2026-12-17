#!/usr/bin/env python3
"""Pins a series plan's ladder to its files: each rung's template and the files beside it, by sha256.

  pin.py <runs-repo>/series/<series>.yaml

A template's path is from the runs repo's root, two directories above the plan; its files sit beside
it. Run it after changing a rung, then raise the plan's version and sign it again (ADR 0006).
"""
import hashlib
import json
import os
import sys


def sha256(path):
    with open(path, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()


def main():
    path = sys.argv[1]
    runs = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    with open(path) as file:
        plan = json.load(file)
    for step in plan.get("ladder", []):
        template = os.path.join(runs, step["template"]["path"])
        step["template"]["sha256"] = sha256(template)
        step["files"] = {name: sha256(os.path.join(os.path.dirname(template), name)) for name in step.get("files", {})}
    with open(path, "w") as file:
        file.write(json.dumps(plan, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
