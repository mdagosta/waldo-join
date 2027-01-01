# A stand-in waldo: `model join --once` plays round 0 as join writes it, with packages under FAKE_STORE.

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml


def git(clone, *args, check=True):
    return subprocess.run(["git", "-C", str(clone), *args], check=check, capture_output=True, text=True)


def local(store, url):
    return Path(os.environ["FAKE_STORE"]) / url.removeprefix("file://").removeprefix(store.removeprefix("file://").rstrip("/") + "/")


def records(directory):
    return {path.name: json.loads(path.read_text()) for path in sorted(directory.glob("*.yaml"))} if directory.exists() else {}


class Join:
    def __init__(self, home, repo, run, identity, email):
        self.identity, self.email = identity, email
        self.home = home
        self.clone = self.home / Path(repo.rstrip("/")).name.removesuffix(".git")
        if not (self.clone / ".git").exists():
            subprocess.run(["git", "clone", "-q", repo, str(self.clone)], check=True)
        self.key = self.home / "signing-key"
        self.run = run

    def commit(self, path, record, message):
        path = self.clone / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2) + "\n")
        path.with_name(path.name + ".sig").unlink(missing_ok=True)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", "waldo-join", str(path)], check=True, capture_output=True)
        git(self.clone, "add", str(path), str(path) + ".sig")
        git(self.clone, "-c", f"user.name={self.identity}", "-c", f"user.email={self.email}", "commit", "-q", "-s", "-m", message)
        for _ in range(5):
            if git(self.clone, "push", "-q", check=False).returncode == 0:
                return True
            if git(self.clone, "pull", "-q", "--rebase", check=False).returncode:
                break
        git(self.clone, "rebase", "--abort", check=False)
        git(self.clone, "reset", "-q", "--hard", "@{u}")
        return False

    def package(self, store, plan, name, content):
        directory = Path(os.environ["FAKE_STORE"]) / plan["name"] / self.identity / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "model.safetensors").write_bytes(content)
        (directory / "config.json").write_text(json.dumps({"name": name}) + "\n")
        files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.iterdir())}
        return files, f"{store.rstrip('/')}/{plan['name']}/{self.identity}/{name}"

    def step(self):
        if git(self.clone, "pull", "-q", "--rebase", check=False).returncode:
            git(self.clone, "rebase", "--abort", check=False)
            git(self.clone, "reset", "-q", "--hard", "@{u}")
        plan = yaml.safe_load((self.clone / self.run / "run.yaml").read_text())["join"]
        name, store, units, replicas = plan["name"], plan["store"], list(plan["units"]), int(plan.get("replicas", 1))
        round_dir = self.clone / self.run / "rounds" / "round-0000"
        claims, submissions, merges = (records(round_dir / kind) for kind in ("claims", "submissions", "merges"))
        base = {"kind": "", "schema": 1, "run": name, "round": 0, "stage": "pretrain", "identity": self.identity, "plan_sha256": ""}
        if merges:
            merge = next(iter(merges.values()))
            print(f"run {name} is complete: {merge['model']} ({merge['model_sha256'][:12]}), {merge['url']}")
            return 0
        held = {record["slot"] for record in claims.values() if record["identity"] == self.identity}
        for slot in sorted(held):
            unit = slot.rsplit("-", 1)[0]
            if unit != "close" and f"{unit}-{self.identity}.yaml" not in submissions:
                model = f"waldo-{name}-r0000-{unit}-{self.identity}"
                print(f"\n== Round 0 (pretrain), unit {unit}: {self.identity} trains {model} ==")
                files, url = self.package(store, plan, model, f"{model} weights\n".encode())
                print(f"   publishing {model} to {url}")
                record = {**base, "kind": "waldo-join-submission", "unit": unit, "model": model,
                          "model_sha256": files["model.safetensors"], "files": files, "tokens": 1000, "url": url}
                self.commit(f"{self.run}/rounds/round-0000/submissions/{unit}-{self.identity}.yaml", record, f"{name} round 0: {unit}")
                return 0
        mine = {slot.rsplit("-", 1)[0] for slot in held}
        for unit in units:
            free = [f"{unit}-{n}" for n in range(1, replicas + 1) if f"{unit}-{n}.yaml" not in claims]
            if unit not in mine and free:
                record = {**base, "kind": "waldo-join-claim", "slot": free[0], "attempt": 1, "created_at": "2026-12-03T00:00:00Z"}
                if not self.commit(f"{self.run}/rounds/round-0000/claims/{free[0]}.yaml", record, f"{name} round 0: claims {free[0]}"):
                    print(f"round 0: another identity claimed {free[0]} first")
                return self.step()
        if len(submissions) < len(units) * replicas or ("close-1.yaml" in claims and "close-1" not in held):
            print(f"round 0: nothing for {self.identity} until others finish")
            return 0
        if "close-1" not in held:
            record = {**base, "kind": "waldo-join-claim", "slot": "close-1", "attempt": 1, "created_at": "2026-12-03T00:00:00Z"}
            if not self.commit(f"{self.run}/rounds/round-0000/claims/close-1.yaml", record, f"{name} round 0: claims close-1"):
                print("round 0: another identity claimed close-1 first")
                return 0
        print(f"\n== Round 0 (pretrain): {self.identity} closes it, one of 1 closers ==")
        weights = hashlib.sha256()
        for submission in submissions.values():
            for file, digest in submission["files"].items():
                path = local(store, submission["url"]) / file
                if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    print(f"   {submission['identity']}'s package: {path} is missing or not what its record pins")
                    return 1
            weights.update(submission["model_sha256"].encode())
        model = f"waldo-{name}-r0000-merge-{weights.hexdigest()[:12]}"
        files, url = self.package(store, plan, model, weights.hexdigest().encode())
        print(f"-- Merge round 0: {len(submissions)} units accepted, 0 dropped")
        accepted = list({record["unit"]: {"unit": record["unit"], "identity": record["identity"]} for record in submissions.values()}.values())
        evidence = [{"unit": unit, "start_loss": 2.0, "replicas": [{"identity": record["identity"], "heldout_loss": 1.5}
                                                                  for record in submissions.values() if record["unit"] == unit]} for unit in units]
        start = plan.get("base") if isinstance(plan.get("base"), dict) else {}
        record = {**base, "kind": "waldo-join-merge", "base_sha256": start.get("model_sha256"), "accepted": accepted, "dropped": [],
                  "evidence": evidence, "model": model,
                  "model_sha256": files["model.safetensors"], "files": files, "url": url}
        (self.home / "models" / model).mkdir(parents=True, exist_ok=True)
        self.commit(f"{self.run}/rounds/round-0000/merges/{self.identity}.yaml", record, f"{name} round 0: merge")
        return 0


def main(args):
    if args[:2] == ["--json", "status"]:
        print(json.dumps({"ready": True, "training": {"ready": True, "execution": {"backend": {"name": "fake"}}}}))
    elif args[:3] == ["--json", "config", "show"]:
        config = Path(os.environ.get("WALDO_CONFIG") or Path(os.environ["HOME"]) / ".config" / "waldo" / "config.json")
        print(json.dumps({"path": str(config), "values": json.loads(config.read_text()) if config.exists() else {}}))
    elif args[:2] == ["config", "set"]:
        config = Path(os.environ["WALDO_CONFIG"])
        settings = json.loads(config.read_text()) if config.exists() else {}
        settings[args[2]] = args[3]
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps(settings))
    elif args[:3] == ["--json", "model", "chat"] and "--prompts" in args:
        for line in sys.stdin:
            print(json.dumps({"model": args[3], "prompt": json.loads(line), "result": {"text": f"{args[3]} answers\x1b[2J"}}))
    elif args[:2] == ["model", "forecast"]:
        print("forecast: ready")
    elif args[:2] == ["model", "join"]:
        repo, run = args[2], args[3]
        option = lambda flag: args[args.index(flag) + 1]
        # join works beside the config it's handed, the one thing waldo-join tells it of its home, and its workers read
        # gpu.throttle live from it: the identity's own.
        config = Path(os.environ.get("WALDO_CONFIG", "/nonexistent"))
        if (config.name, config.parent.name) != ("waldo-config.json", option("--identity")) or not config.is_absolute():
            print(f"fake waldo: join runs with WALDO_CONFIG={config}, not its identity's", file=sys.stderr)
            return 1
        return Join(config.parent, repo, run, option("--identity"), option("--email")).step()
    else:
        print(f"fake waldo: {' '.join(args)}?", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
