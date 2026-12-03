import base64
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

from test_relay import ROOT, RUN, World, claim, relay, setUpModule, sign  # noqa: F401 (setUpModule runs here too)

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
                    "run": f"runs/{RUN}", "state": "open", "next": None}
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
        self.relay.finish("python")
        self.assertEqual(self.upload(b"late")[0], 403, "a finished segment takes no packages")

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
