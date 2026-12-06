import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import unittest.mock
import urllib.error
import urllib.request

from test_relay import ROOT, RUN, Quiet, World, claim, relay, setUpModule, sign, submission  # noqa: F401 (setUpModule runs here too)

RUN2 = "relay-test-v2"


def request(url, data=None, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers or {}), timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class EndpointTest(World):
    def page(self, series):
        status, body = request(f"{self.url}runs/{series}")
        return json.loads(body) if status == 200 else status

    def upload(self, data, identity="alice", run=f"runs/{RUN}", size=None, sha256=None):
        sha256 = sha256 or hashlib.sha256(data).hexdigest()
        signature = sign(f"{sha256} {size or len(data)} {run}\n", self.keys[identity], relay.PACKAGE_NAMESPACE)
        headers = {"X-Waldo-Run": run, "X-Waldo-Identity": identity, "X-Waldo-Signature": base64.b64encode(signature.encode()).decode()}
        return request(f"{self.url}packages/{hashlib.sha256(data).hexdigest()}", data, headers)

    def test_a_series_page_follows_its_segments(self):
        self.assertEqual(self.page("python"), 404)
        self.relay.announce("python", f"runs/{RUN}")
        expected = {"series": "python", "repo": self.runs, "relay": self.url.rstrip("/"), "packages": f"{self.url}packages",
                    "run": f"runs/{RUN}", "state": "open", "next": None, "ends_after": None, "requests": f"{self.url}requests", "protocol": 1}
        self.assertEqual(self.page("python"), expected)
        path, text = claim("alice")
        self.submit(path, text, sign(text, self.keys["alice"]))
        self.assertEqual(self.page("python")["state"], "running", "a segment runs from its first record")
        self.add_run(RUN2, self.keys)
        self.relay.announce("python", f"runs/{RUN2}")
        self.assertEqual(self.page("python")["next"], {"run": f"runs/{RUN2}", "state": "open"})
        self.relay.finish("python")
        self.assertEqual((self.page("python")["run"], self.page("python")["next"]), (f"runs/{RUN2}", None))
        self.relay.finish("python")
        self.assertEqual(self.page("python")["state"], "finished")
        with self.assertRaises(ValueError):
            self.relay.finish("python")

    def test_a_segment_needs_a_run_file(self):
        with self.assertRaisesRegex(ValueError, "no runs/nope/run.yaml"):
            self.relay.announce("python", "runs/nope")
        with self.assertRaises(ValueError):
            self.relay.announce("Python!", f"runs/{RUN}")

    def test_the_organizer_announces_from_the_command_line(self):
        state = os.path.dirname(self.relay.clone.directory)
        announced = subprocess.run([sys.executable, os.path.join(ROOT, "relay.py"), "--url", self.runs, "--state", state,
                                    "announce", "python", f"runs/{RUN}"], capture_output=True, text=True)
        self.assertEqual(announced.returncode, 0, announced.stderr)
        self.assertEqual(json.loads(announced.stdout)["run"], f"runs/{RUN}")
        self.assertEqual(self.page("python")["state"], "open", "the serving relay sees it")

    def test_packages_go_up_signed_and_come_down_to_anyone(self):
        data = b"weights\n" * 1000
        sha256 = hashlib.sha256(data).hexdigest()
        self.assertEqual(self.upload(data)[0], 403, "no series has this run yet")
        self.relay.announce("python", f"runs/{RUN}")
        self.assertEqual(self.upload(data, size=1)[0], 403, "signed for another size")
        self.assertEqual(self.upload(data, sha256="0" * 64)[0], 403, "signed for another package")
        status, body = self.upload(b"other bytes", sha256=sha256)
        self.assertEqual(status, 403, "signed for these bytes' sha256, posted at another")
        self.assertEqual(self.upload(data)[0], 201)
        self.assertEqual(request(f"{self.url}packages/{sha256}"), (200, data))
        self.assertEqual(request(f"{self.url}packages/{'1' * 64}")[0], 404)
        late, queued = b"a merge uploaded after the organizer finished", b"one whose record is still in the queue"
        for identity, package in (("alice", late), ("bob", queued)):
            path, text = submission(identity)
            text = text.replace('"tokens": 0', f'"tokens": 0, "files": {{"model.safetensors": "{hashlib.sha256(package).hexdigest()}"}}')
            self.assertEqual(self.submit(path, text, sign(text, self.keys[identity]), [f"{identity} <{identity}@waldo.invalid>"])[0], 201)
            if identity == "alice":
                with self.relay.lock:
                    self.relay.flush()
        self.relay.finish("python")
        self.assertEqual(self.upload(b"late")[0], 403, "a finished segment takes no new packages")
        self.assertEqual(self.upload(late)[0], 201, "but takes those its records pin")
        self.assertEqual(self.upload(queued)[0], 201, "committed or not yet")

    def test_an_upload_the_relay_cant_check_now_is_told_to_try_again(self):
        self.relay.announce("python", f"runs/{RUN}")
        path, text = claim("alice")
        failed = subprocess.CalledProcessError(128, ["git", "-C", "/srv/relay/clone", "fetch"])
        with unittest.mock.patch.object(self.relay.clone, "fetch", side_effect=failed), unittest.mock.patch("sys.stderr") as log:
            record = json.dumps({"path": path, "record": text, "signature": sign(text, self.keys["alice"]), "signoffs": []}).encode()
            for status, body in (self.upload(b"weights"), request(f"{self.url}records", record, {"Content-Type": "application/json"})):
                self.assertEqual((status, json.loads(body)), (503, {"error": "the relay can't reach the runs repo; try again later"}))
        self.assertIn("/srv/relay/clone", "".join(str(call) for call in log.write.call_args_list), "the detail, in the relay's own log")

    def test_a_package_whose_bytes_dont_match_is_refused(self):
        self.relay.announce("python", f"runs/{RUN}")
        data = b"weights"
        sha256 = hashlib.sha256(data).hexdigest()
        signature = sign(f"{sha256} 7 runs/{RUN}\n", self.keys["alice"], relay.PACKAGE_NAMESPACE)
        headers = {"X-Waldo-Run": f"runs/{RUN}", "X-Waldo-Identity": "alice", "X-Waldo-Signature": base64.b64encode(signature.encode()).decode()}
        self.assertEqual(request(f"{self.url}packages/{sha256}", b"wEights", headers)[0], 422)
        self.assertEqual(request(f"{self.url}packages/{sha256}")[0], 404)
        headers["X-Waldo-Signature"] = "not base64!"
        self.assertEqual(request(f"{self.url}packages/{sha256}", data, headers)[0], 400)

    def test_only_a_run_identity_may_upload(self):
        self.add_run(RUN2, {"alice": self.keys["alice"]})
        self.relay.announce("python", f"runs/{RUN2}")
        self.assertEqual(self.upload(b"weights", identity="bob", run=f"runs/{RUN2}")[0], 403)
        self.assertEqual(self.upload(b"weights", identity="alice", run=f"runs/{RUN2}")[0], 201)

    def test_a_run_is_in_a_series_once(self):
        self.relay.announce("python", f"runs/{RUN}")
        with self.assertRaisesRegex(ValueError, "already in python"):
            self.relay.announce("python", f"runs/{RUN}")

    def test_the_page_shows_no_credentials(self):
        self.relay.clone.url = "https://x-access-token:secret@github.com/o/runs.git"
        self.relay.announce("python", f"runs/{RUN}")
        self.assertEqual(self.page("python")["repo"], "https://github.com/o/runs")

    def test_an_upload_cut_off_leaves_nothing_behind(self):
        self.relay.announce("python", f"runs/{RUN}")
        self.addCleanup(setattr, Quiet, "timeout", Quiet.timeout)
        Quiet.timeout = 0.5
        data = b"x" * 1000
        sha256 = hashlib.sha256(data).hexdigest()
        signature = base64.b64encode(sign(f"{sha256} 1000 runs/{RUN}\n", self.keys["alice"], relay.PACKAGE_NAMESPACE).encode()).decode()
        with socket.create_connection(("127.0.0.1", int(self.url.split(":")[2].strip("/")))) as stalled:
            stalled.sendall(f"POST /packages/{sha256} HTTP/1.1\r\nContent-Length: 1000\r\nX-Waldo-Run: runs/{RUN}\r\n"
                            f"X-Waldo-Identity: alice\r\nX-Waldo-Signature: {signature}\r\n\r\n".encode() + data[:10])
            stalled.recv(1)  # the relay hangs up once its timeout passes
        incoming = os.path.join(self.relay.packages.root, "incoming")
        deadline = time.monotonic() + 5
        while os.listdir(incoming) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(os.listdir(incoming), [])
        open(os.path.join(incoming, "left-by-a-crash"), "w").close()
        self.assertEqual(os.listdir(os.path.join(relay.Directory(self.relay.packages.root).root, "incoming")), [], "swept at start")
