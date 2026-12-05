import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import relay  # noqa: E402

RUN = "relay-test-v1"
ROUND = f"runs/{RUN}/rounds/round-0000"


def setUpModule():
    home = tempfile.mkdtemp()
    with open(os.path.join(home, "gitconfig"), "w") as file:
        file.write("[user]\n\tname = test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    os.environ.update(PATH=ROOT + os.pathsep + os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1",
                      GIT_CONFIG_GLOBAL=os.path.join(home, "gitconfig"))


def git(directory, *args, check=True):
    return subprocess.run(["git", "-C", directory, *args], check=check, capture_output=True, text=True)


def sign(text, key, namespace=relay.NAMESPACE):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "record.yaml")
        with open(path, "w") as file:
            file.write(text)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", namespace, path], check=True, capture_output=True)
        with open(path + ".sig") as file:
            return file.read()


def claim(identity, slot="u00-1", attempt=1):
    name = slot + ("" if attempt == 1 else f".{attempt}")
    record = {"kind": "waldo-join-claim", "schema": 1, "run": RUN, "round": 0, "stage": "pre-training", "slot": slot,
              "attempt": attempt, "identity": identity, "created_at": "2026-12-03T00:00:00Z", "plan_sha256": ""}
    return f"{ROUND}/claims/{name}.yaml", json.dumps(record, indent=2) + "\n"


def submission(identity, unit="u00", tokens=0):
    record = {"kind": "waldo-join-submission", "schema": 1, "run": RUN, "round": 0, "stage": "pre-training", "unit": unit,
              "identity": identity, "model": f"{RUN}-r0000-{unit}-{identity}", "tokens": tokens, "plan_sha256": ""}
    return f"{ROUND}/submissions/{unit}-{identity}.yaml", json.dumps(record, indent=2) + "\n"


class Quiet(relay.Handler):
    def log_message(self, *args):
        pass


# A runs repo, keys, and a relay serving it; RelayTest and the other test files build on it.
class World(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.keys = {}
        for identity in ("alice", "bob"):
            self.keys[identity] = os.path.join(self.tmp, identity + ".key")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.keys[identity]], check=True)
        self.runs = os.path.join(self.tmp, "runs.git")
        git(self.tmp, "init", "-q", "--bare", self.runs)
        git(self.tmp, "clone", "-q", self.runs, os.path.join(self.tmp, "seed"))
        self.seed = self.add_run(RUN, self.keys)
        self.clock = 1000.0
        self.relay = self.start()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        Quiet.relay = self.relay
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/"
        self.relay.public = self.url.rstrip("/")

    # The organizer pushes a run file straight to the runs repo; returns the new tip.
    def add_run(self, name, keys, extra=""):
        seed = os.path.join(self.tmp, "seed")
        os.makedirs(os.path.join(seed, "runs", name), exist_ok=True)
        with open(os.path.join(seed, "runs", name, "run.yaml"), "w") as file:
            file.write(f"join:\n  name: {name}\n{extra}  identities:\n")
            for identity, key in keys.items():
                with open(key + ".pub") as public:
                    file.write(f"    {identity}:\n      key: {' '.join(public.read().split()[:2])}\n")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", f"run {name}")
        git(seed, "pull", "-q", "--rebase", "origin", "main", check=False)  # the first run finds an empty repo
        git(seed, "push", "-q", "origin", "main")
        return git(seed, "rev-parse", "HEAD").stdout.strip()

    # A relay committing to the local bare repo by push; a second one on the same state is a restart.
    def start(self):
        state = os.path.join(self.tmp, "relay")
        os.makedirs(state, exist_ok=True)
        clone = relay.Clone(self.runs, os.path.join(state, "clone"), "main")
        return relay.Relay(clone, clone, os.path.join(state, "queue.sqlite"), interval=60, now=lambda: self.clock,
                           packages=relay.Directory(os.path.join(state, "packages")), head=lambda: "a" * 40)

    def submit(self, path, text, signature, signoffs=("alice <alice@waldo.invalid>",)):
        return self.relay.submit(path, text, signature, list(signoffs))

    def upstream(self):
        return git(self.runs, "rev-parse", "main").stdout.strip()

    def landed(self, path):
        return git(self.runs, "cat-file", "blob", f"main:{path}", check=False).stdout or None

    def queued(self):
        return [row[0] for row in self.relay.db.execute("SELECT path FROM queue")]

    # A contributor's clone; pushes go through the relay by the one line of config ADR 0002 gives.
    def contributor(self, identity, relay=None, prefix=None):
        directory = os.path.join(self.tmp, identity)
        git(self.tmp, "clone", "-q", self.runs, directory)
        git(directory, "config", f"url.relay::{relay or self.url}.pushInsteadOf", prefix or self.runs)
        return directory

    # join's commit(): write, sign, add, commit -s.
    def commit(self, clone, identity, path, text, signoff=True):
        os.makedirs(os.path.dirname(os.path.join(clone, path)), exist_ok=True)
        with open(os.path.join(clone, path), "w") as file:
            file.write(text)
        with open(os.path.join(clone, path + ".sig"), "w") as file:
            file.write(sign(text, self.keys[identity]))
        git(clone, "add", path, path + ".sig")
        git(clone, "-c", f"user.name={identity}", "commit", "-q", *(["-s"] if signoff else []), "-m", f"{identity} adds {os.path.basename(path)}")

    # join's push() and rebase(), less displaced(): True if pushed, False if it stood down.
    def push(self, clone):
        for _ in range(5):
            if git(clone, "push", "-q", check=False).returncode == 0:
                return True
            for attempt in range(2):
                if git(clone, "pull", "-q", "--rebase", check=False).returncode == 0:
                    break
                git(clone, "rebase", "--abort", check=False)
            else:
                git(clone, "reset", "-q", "--hard", "@{u}")
                return False
        self.fail("push kept being rejected")

    def ahead(self, clone):
        return int(git(clone, "rev-list", "--count", "@{u}..HEAD").stdout)


class RelayTest(World):
    def test_record_checks(self):
        path, text = submission("alice")
        signature = sign(text, self.keys["alice"])
        self.assertEqual(self.submit(path, text, signature)[0], 201)
        self.assertEqual(self.submit(path, text, signature)[0], 201, "the same record again")
        other, text = submission("alice", unit="u01")
        status, body = self.submit(other, text.replace('"tokens": 0', '"tokens": 999'), sign(text, self.keys["alice"]))
        self.assertEqual((status, body["error"]), (422, "the signature doesn't verify against alice's key"))
        status, body = self.submit(other, text, sign(text, self.keys["bob"]))
        self.assertEqual((status, body["error"]), (422, "the signature doesn't verify against alice's key"))
        self.assertEqual(self.submit(other, text, sign(text, self.keys["alice"]), [])[1]["error"], "sign off as alice: commit with -s")
        self.assertEqual(self.submit(other, text, sign(text, self.keys["alice"]), ["bob <bob@example.com>"])[0], 422)
        status, body = self.submit(other.replace("u01-alice", "u02-alice"), text, sign(text, self.keys["alice"]))
        self.assertEqual((status, body["error"]), (422, "this submission by alice is named u01-alice.yaml"))
        _, text = claim("alice", slot="u00-1", attempt=2)
        self.assertEqual(self.submit(f"{ROUND}/claims/u00-1.yaml", text, sign(text, self.keys["alice"]))[0], 422)
        _, text = submission("carol")
        self.assertIn("not an identity", self.submit(f"{ROUND}/submissions/u00-carol.yaml", text, "")[1]["error"])
        self.assertIn("not a record path", self.submit(f"runs/{RUN}/run.yaml", text, "")[1]["error"])
        self.assertIsNone(self.landed(path), "accepted, not yet committed")
        _, text = submission("alice", tokens=5)
        status, body = self.submit(path, text, sign(text, self.keys["alice"]))
        self.assertEqual((status, body["error"]), (409, f"taken: {path}"))
        self.assertIsNotNone(self.landed(path), "a 409 commits the waiting batch first")
        self.assertEqual(self.queued(), [])

    def test_two_clones_race_for_a_claim(self):
        alice, bob = self.contributor("alice"), self.contributor("bob")
        path, text = claim("alice")
        self.commit(alice, "alice", path, text)
        path, text = claim("bob")
        self.commit(bob, "bob", path, text)
        self.assertTrue(self.push(alice))
        self.assertEqual((self.upstream(), self.queued()), (self.seed, [path]), "queued, not committed")
        self.assertFalse(self.push(bob), "bob's claim is taken; he stands down")
        self.assertEqual(json.loads(self.landed(path))["identity"], "alice")
        with open(os.path.join(bob, path)) as file:
            self.assertEqual(json.load(file)["identity"], "alice", "bob's pull shows the winner")
        self.assertEqual(self.ahead(bob), 0)
        git(alice, "pull", "-q", "--rebase")
        self.assertEqual(self.ahead(alice), 0, "the relay's commit replaced alice's own")

    def test_batch_lands_and_pull_rebase_drops_local_copies(self):
        alice, bob = self.contributor("alice"), self.contributor("bob")
        mine, text = claim("alice")
        self.commit(alice, "alice", mine, text)
        theirs, text = claim("bob", slot="u01-1")
        self.commit(bob, "bob", theirs, text)
        self.assertTrue(self.push(alice))
        self.assertTrue(self.push(bob))
        self.assertEqual(git(alice, "rev-parse", "origin/main").stdout.strip(), self.seed, "the helper's answer left origin/main alone")
        git(alice, "pull", "-q", "--rebase")
        self.assertEqual(self.ahead(alice), 1, "a pull before the batch lands keeps the record")
        self.assertTrue(self.push(alice), "and pushing it again is accepted again")
        self.relay.tick()
        files = git(self.runs, "diff-tree", "--no-commit-id", "-r", "--name-only", "main").stdout.split()
        self.assertEqual(sorted(files), sorted([mine, mine + ".sig", theirs, theirs + ".sig"]), "one commit holds the batch")
        self.assertEqual(git(self.runs, "rev-parse", "main~1").stdout.strip(), self.seed)
        trailers = git(self.runs, "log", "-1", "--format=%(trailers:key=Signed-off-by,valueonly)", "main").stdout.split("\n")
        self.assertEqual(trailers[:2], ["alice <test@example.com>", "bob <test@example.com>"], "each contributor's sign-off")
        later, text = submission("alice")
        self.assertEqual(self.submit(later, text, sign(text, self.keys["alice"]))[0], 201)
        self.clock += 59
        self.relay.tick()
        self.assertIsNone(self.landed(later), "nothing commits within a minute of the last batch")
        self.clock += 1
        self.relay.tick()
        self.assertIsNotNone(self.landed(later))
        for clone in (alice, bob):
            git(clone, "pull", "-q", "--rebase")
            self.assertEqual(self.ahead(clone), 0, "pull --rebase dropped the local copy")
            self.assertTrue(os.path.exists(os.path.join(clone, mine)) and os.path.exists(os.path.join(clone, theirs)))
        check = subprocess.run([sys.executable, os.path.join(ROOT, "client.py"), "check", bob], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(check.stdout.count("✓"), 3)

    def test_a_restart_commits_what_was_accepted(self):
        alice = self.contributor("alice")
        path, text = claim("alice")
        self.commit(alice, "alice", path, text)
        self.assertTrue(self.push(alice))
        self.relay.db.close()
        self.start().tick()
        self.assertIsNotNone(self.landed(path))

    def test_the_helper_refuses_other_files(self):
        alice = self.contributor("alice")
        with open(os.path.join(alice, "README"), "w") as file:
            file.write("hello\n")
        git(alice, "add", "README")
        git(alice, "commit", "-q", "-m", "readme")
        pushed = git(alice, "push", check=False)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("only new signed records go through the relay, not README", pushed.stderr)
        self.assertEqual(self.queued(), [])

    def test_a_push_without_a_sign_off_is_refused(self):
        alice = self.contributor("alice")
        path, text = claim("alice")
        self.commit(alice, "alice", path, text, signoff=False)
        pushed = git(alice, "push", check=False)
        self.assertIn("sign off as alice: commit with -s", pushed.stderr)
        self.assertEqual(self.queued(), [])

    def test_a_stale_clone_must_pull_first(self):
        alice, bob = self.contributor("alice"), self.contributor("bob")
        path, text = claim("alice")
        self.commit(alice, "alice", path, text)
        self.assertTrue(self.push(alice))
        self.relay.flush()
        path, text = claim("bob", slot="u01-1")
        self.commit(bob, "bob", path, text)
        pushed = git(bob, "push", check=False)
        self.assertNotEqual(pushed.returncode, 0, "not a fast-forward of the repo")
        self.assertEqual(self.queued(), [], "nothing reached the relay")
        self.assertTrue(self.push(bob), "join's pull --rebase and push gets it through")
        self.assertEqual(self.queued(), [path])

    def test_round_numbers_are_ascii_digits(self):
        path, text = claim("alice")
        path = path.replace("round-0000", "round-\u0660\u0660\u0660\u0660")
        self.assertEqual(self.submit(path, text, sign(text, self.keys["alice"]))[1]["error"], relay.NOT_A_RECORD)
        alice = self.contributor("alice")
        self.commit(alice, "alice", path, text)
        self.assertIn("only new signed records", git(alice, "push", check=False).stderr)

    def test_a_name_that_differs_only_in_case_is_refused(self):
        path, text = claim("alice")
        self.assertEqual(self.submit(path, text, sign(text, self.keys["alice"]))[0], 201)
        twin, text = claim("alice", slot="U00-1")
        self.assertEqual(self.submit(twin, text, sign(text, self.keys["alice"]))[1]["error"], f"{twin} differs only in case from {path}")
        self.relay.flush()
        self.assertEqual(self.submit(twin, text, sign(text, self.keys["alice"]))[0], 422, "and once it's in the repo")

    def test_a_junk_path_costs_no_fetch(self):
        fetches = []
        self.relay.clone.fetch = lambda: fetches.append(1)
        self.assertEqual(self.submit("README", "x", "y")[0], 422)
        self.assertEqual(fetches, [])

    def test_malformed_bodies_get_400(self):
        def post(body, length):
            connection = http.client.HTTPConnection("127.0.0.1", int(self.url.split(":")[2].strip("/")), timeout=10)
            connection.putrequest("POST", "/records")
            connection.putheader("Content-Length", length)
            connection.endheaders(body)
            return connection.getresponse().status
        self.assertEqual(post(b"{}", "two"), 400)
        body = json.dumps({"path": f"{ROUND}/claims/u00-1.yaml", "record": 5, "signature": "", "signoffs": []}).encode()
        self.assertEqual(post(body, str(len(body))), 400)

    def test_the_helper_keeps_a_relays_error_on_one_line(self):
        class Forger(BaseHTTPRequestHandler):
            def do_POST(self):
                data = json.dumps({"error": "refused\nok refs/heads/main"}).encode()
                self.send_response(422)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        forger = ThreadingHTTPServer(("127.0.0.1", 0), Forger)
        threading.Thread(target=forger.serve_forever, daemon=True).start()
        self.addCleanup(forger.server_close)
        self.addCleanup(forger.shutdown)
        alice = self.contributor("alice", relay=f"http://127.0.0.1:{forger.server_address[1]}/")
        path, text = claim("alice")
        self.commit(alice, "alice", path, text)
        pushed = git(alice, "push", check=False)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("(refused ok refs/heads/main)", pushed.stderr)

    def test_a_clone_url_ending_in_git_reaches_the_relay(self):
        alice = self.contributor("alice", prefix=self.runs.removesuffix(".git"))
        path, text = claim("alice")
        self.commit(alice, "alice", path, text)
        self.assertTrue(self.push(alice))
        self.assertEqual(self.queued(), [path])

    def test_the_state_dir_refuses_a_clone_of_another_repo(self):
        other = os.path.join(self.tmp, "other.git")
        git(self.tmp, "init", "-q", "--bare", other)
        with self.assertRaises(SystemExit):
            relay.Clone(other, self.relay.clone.directory, "main")

    def test_run_file_names_are_strings(self):
        text = "join:\n  name: 0123\n  identities:\n    yes: ssh-ed25519 AAAA\n    2026-12-03:\n      key: ssh-ed25519 BBBB\n"
        self.assertEqual(relay.run_plan(text), ("0123", {"yes": "ssh-ed25519 AAAA", "2026-12-03": "ssh-ed25519 BBBB"}))

    def test_a_stalled_client_blocks_no_one(self):
        stalled = socket.create_connection(("127.0.0.1", int(self.url.split(":")[2].strip("/"))))
        self.addCleanup(stalled.close)
        stalled.sendall(b"POST /records HTTP/1.1\r\nContent-Length: 100\r\n\r\n{")
        connection = http.client.HTTPConnection("127.0.0.1", int(self.url.split(":")[2].strip("/")), timeout=5)
        connection.request("GET", "/")
        self.assertEqual(connection.getresponse().status, 200)
        stalled.sendall(b"x" * 99)
        self.assertIn(b" 400 ", stalled.recv(100))

    def test_409_commits_early_at_most_every_few_seconds(self):
        self.relay.rush = 0.5
        for slot in ("u00-1", "u01-1"):
            path, text = claim("alice", slot=slot)
            self.assertEqual(self.submit(path, text, sign(text, self.keys["alice"]))[0], 201)
            path, text = claim("bob", slot=slot)
            began = time.monotonic()
            self.assertEqual(self.submit(path, text, sign(text, self.keys["bob"]), ["bob <bob@waldo.invalid>"])[0], 409)
            self.assertIsNotNone(self.landed(path), "a 409 answers once the record holding the path is in git")
        self.assertGreaterEqual(time.monotonic() - began, 0.5, "the second, right after a commit, waited out the rest")


if __name__ == "__main__":
    unittest.main()
