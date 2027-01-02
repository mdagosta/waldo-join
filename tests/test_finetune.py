import json
import resource
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "series", "code", "finetune"))
import finetune  # noqa: E402
import programs  # noqa: E402
import score  # noqa: E402
import yaml  # noqa: E402

SCORE = os.path.join(ROOT, "series", "code", "finetune", "score.py")

GOOD = {
    "python": 'print("hello, world")\n',
    "typescript": 'const name: string = "world";\nconsole.log(`hello, ${name}`);\n',
    "go": 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hello, world")\n}\n',
    "rust": 'fn main() {\n    println!("hello, world");\n}\n',
}
BAD = {  # one that doesn't build, or fails
    "python": 'print("hello, world"\n',
    "typescript": 'throw new Error("no");\n',
    "go": 'package main\n\nfunc main() {\n\tfmt.Println("hello, world")\n}\n',
    "rust": 'fn main() {\n    println!("hello, world")\n',
}


def confined(test):
    return unittest.skipUnless(programs.confinement(), "nothing confines a program on this platform")(test)


def sandboxed(test):
    return unittest.skipUnless(programs.confinement() == "sandbox-exec", "only sandbox-exec confines this")(test)


def running(words):
    """Whether a process whose command line holds words is running: from /proc, or ps where there's none (macOS)."""
    if not os.path.isdir("/proc"):
        return any(words in line for line in subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True,
                                                            check=True).stdout.splitlines())
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as file:
                if words.encode() in file.read().replace(b"\0", b" "):
                    return True
        except OSError:
            pass
    return False


class ProgramsTest(unittest.TestCase):
    def test_each_language_runs_a_good_program_and_refuses_a_bad_one(self):
        for language in programs.FILES:
            with self.subTest(language):
                if programs.toolchain(language) is None:
                    print(f"\nskipped {language}: no toolchain", file=sys.stderr)
                    continue
                self.assertEqual(programs.run(language, GOOD[language]), ("hello, world\n", ""))
                self.assertIsNone(programs.run(language, BAD[language]))

    def test_a_program_that_runs_too_long_is_stopped_with_all_it_started(self):
        began = time.monotonic()
        self.assertIsNone(programs.run("python", "import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', '1 # left-1\\nwhile True: pass'])\n"
                                                 "while True: pass\n", timeout=1))
        self.assertLess(time.monotonic() - began, 5)
        self.assertFalse(running("# left-1"))

    def test_a_program_that_leaves_its_process_group_is_stopped_too(self):
        adopting = programs.adopting
        for followed in (False, True):  # macOS follows by parent; Linux adopts, and follows here too
            with self.subTest(followed=followed), unittest.mock.patch.object(programs, "adopting", lambda: not followed and adopting()):
                self.assertIsNone(programs.run("python", "import os\nif os.fork() == 0:\n    os.setsid()\n    os.execvp('sleep', ['sleep', '31.4159'])\n"
                                                         "os.wait()\n", timeout=1))
                self.assertFalse(running("sleep 31.4159"))

    def test_a_program_whose_middle_process_leaves_is_stopped_too(self):
        adopting = programs.adopting
        for followed in (False, True):
            with self.subTest(followed=followed), unittest.mock.patch.object(programs, "adopting", lambda: not followed and adopting()):
                self.assertIsNone(programs.run("python", "import os, time\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n"
                                                         "        os.execvp('sleep', ['sleep', '31.4158'])\n    time.sleep(0.5)\n    os._exit(0)\n"
                                                         "time.sleep(30)\n", timeout=2))
                self.assertFalse(running("sleep 31.4158"))

    def test_a_program_already_ended_when_its_group_is_killed_is_no_error(self):
        # macOS answers killpg with EPERM, not ESRCH, when the group holds only its unreaped leader (the Mac, 2026-12-31).
        def ended(group, signal):
            raise PermissionError(1, "Operation not permitted")
        with unittest.mock.patch.object(programs.os, "killpg", ended):
            self.assertEqual(programs.run("python", 'print("done")\n'), ("done\n", ""))

    def test_a_followed_program_gets_its_timeout_in_cpu_time(self):
        # Only where its processes are followed (macOS): where they're adopted (Linux), a parallel answer keeps its score.
        adopting, limit = programs.adopting, "import resource\nprint(resource.getrlimit(resource.RLIMIT_CPU)[0])\n"
        for followed, expected in ((True, "7\n"), (False, f"{resource.RLIM_INFINITY}\n")):
            with self.subTest(followed=followed), unittest.mock.patch.object(programs, "adopting", lambda: not followed and adopting()):
                if not followed and not adopting():
                    continue  # nothing adopts here: always followed
                self.assertEqual(programs.run("python", limit, timeout=7), (expected, ""))

    def test_a_program_that_writes_too_much_is_stopped_at_once(self):
        began = time.monotonic()
        self.assertIsNone(programs.run("python", 'while True:\n    print("x" * 1000)\n'))
        self.assertLess(time.monotonic() - began, 5)  # by the output limit, not the timeout
        self.assertIsNone(programs.run("python", 'import sys\ntry:\n    print("x" * 2000000)\nexcept OSError:\n    pass\n'))

    def test_a_program_sees_none_of_the_environment(self):
        with unittest.mock.patch.dict(os.environ, {"WALDO_TEST_TOKEN": "secret"}):
            stdout, _ = programs.run("python", "import os\nprint(sorted(os.environ))\n")
        self.assertNotIn("WALDO_TEST_TOKEN", stdout)

    @confined
    def test_a_program_writes_only_in_its_directory(self):
        with tempfile.TemporaryDirectory() as outside:
            target = os.path.join(os.path.realpath(outside), "written")
            self.assertIsNone(programs.run("python", f"open({target!r}, 'w').write('x')\n"))
            self.assertFalse(os.path.exists(target))
        self.assertEqual(programs.run("python", "open('here', 'w').write('x')\nprint(open('here').read())\n"), ("x\n", ""))

    @confined
    def test_a_program_reads_nothing_in_the_home_folder(self):
        with tempfile.NamedTemporaryFile("w", dir=os.path.expanduser("~"), prefix=".finetune-test-") as secret:
            secret.write("secret")
            secret.flush()
            self.assertIsNone(programs.run("python", f"print(open({secret.name!r}).read())\n"))

    @confined
    def test_a_program_reads_nothing_beside_its_directory(self):
        for place in sorted({tempfile.gettempdir(), "/tmp"}):  # where its scratch directory is made, and the shared one
            with self.subTest(place), tempfile.NamedTemporaryFile("w", dir=place, prefix=".finetune-test-") as bait:
                bait.write("secret")
                bait.flush()
                ran = programs.run("python", f"print(open({bait.name!r}).read())\n")
                self.assertNotIn("secret", ran[0] if ran else "")

    @confined
    def test_a_program_reads_nothing_beside_its_toolchain(self):
        # Node and rustc can sit in a prefix shared with other things, ~/.local say; Go's root is its own.
        reads = {"typescript": 'import * as fs from "fs";\nconsole.log(fs.readFileSync(@PATH@, "utf8"));\n',
                 "rust": 'fn main() {\n    println!("{}", std::fs::read_to_string(@PATH@).unwrap());\n}\n'}
        for language, source in reads.items():
            chain = programs.toolchain(language)
            if chain is None:
                continue
            prefix = os.path.dirname(os.path.dirname(chain["build" if "build" in chain else "run"][0]))
            if not os.access(prefix, os.W_OK):
                continue
            with self.subTest(language), tempfile.NamedTemporaryFile("w", dir=prefix, prefix=".finetune-test-") as bait:
                bait.write("secret")
                bait.flush()
                ran = programs.run(language, source.replace("@PATH@", json.dumps(bait.name)))
                self.assertNotIn("secret", ran[0] if ran else "")

    @confined
    def test_a_program_writes_to_no_terminal(self):
        leader, follower = os.openpty()
        try:
            self.assertIsNone(programs.run("python", f"open({os.ttyname(follower)!r}, 'w').write('injected')\n"))
            os.set_blocking(leader, False)
            with self.assertRaises(BlockingIOError):
                os.read(leader, 100)
        finally:
            os.close(leader)
            os.close(follower)

    def test_a_program_starts_only_so_many_processes(self):
        ran = programs.run("python", "import os, time\nstarted = 0\ntry:\n    while started < 1500:\n        if os.fork() == 0:\n"
                                     "            time.sleep(30)\n            os._exit(0)\n        started += 1\nexcept OSError:\n    pass\n"
                                     "print(started)\n", timeout=20)
        self.assertLess(int(ran[0]), 1500)

    @unittest.skipUnless(sys.platform.startswith("linux"), "macOS doesn't hold a process to RLIMIT_DATA")
    def test_a_program_takes_only_so_much_memory(self):
        self.assertIsNone(programs.run("python", "import mmap\nmmap.mmap(-1, 16 << 30, flags=mmap.MAP_PRIVATE)\n"))

    def test_a_program_holding_too_much_memory_is_stopped_where_no_rlimit_holds_it(self):
        began = time.monotonic()
        with unittest.mock.patch.object(programs, "MEMORY_RLIMIT", False), unittest.mock.patch.object(programs, "MEMORY_BYTES", 128 << 20):
            self.assertIsNone(programs.run("python", 'import time\nheld = b"x" * (512 << 20)\ntime.sleep(30)\n', timeout=20))
            self.assertEqual(programs.run("python", 'print("small")\n'), ("small\n", ""))
        self.assertLess(time.monotonic() - began, 10)  # by the watch, not the timeout

    @unittest.skipUnless(os.path.isdir("/proc"), "checked against /proc")
    def test_ps_counts_the_users_processes(self):
        mine = sum(1 for pid in filter(str.isdigit, os.listdir("/proc")) if os.stat(f"/proc/{pid}").st_uid == os.getuid())
        self.assertLess(abs(programs.listed() - mine), 10)

    def test_the_macos_profile_denies_what_it_doesnt_allow(self):
        profile = programs.sandbox_profile(["/opt/tool"], ["/scratch"])
        self.assertIn("(deny default)", profile)
        self.assertNotIn("(allow default)", profile)
        self.assertNotIn("/dev/tty", profile)
        self.assertNotIn("(allow file-read*)", profile.splitlines())  # reads only beneath its paths
        read = next(line for line in profile.splitlines() if line.startswith("(allow file-read* "))
        self.assertIn('(literal "/")', read)  # the root itself, which every program lists (the Mac, 2026-12-30)
        self.assertNotIn('(subpath "/")', read)
        looked_up = next(line for line in profile.splitlines() if "mach-lookup" in line)
        self.assertEqual(looked_up, "(allow mach-lookup " + " ".join(f'(global-name "{name}")' for name in programs.SERVICES) + ")")

    @sandboxed
    def test_a_program_reaches_no_other_app(self):
        # osascript drives an app by Apple Events, through these two services: here they can't be found.
        ran = programs.run("python", "import ctypes\nsystem = ctypes.CDLL('/usr/lib/libSystem.B.dylib')\n"
                                     "port = ctypes.c_uint.in_dll(system, 'bootstrap_port')\nfound = ctypes.c_uint()\n"
                                     "for name in (b'com.apple.coreservices.appleevents', b'com.apple.coreservices.launchservicesd'):\n"
                                     "    print(system.bootstrap_look_up(port, name, ctypes.byref(found)))\n")
        self.assertIsNotNone(ran)
        self.assertNotIn("0", ran[0].split())

    @sandboxed
    def test_a_program_signals_nothing_outside_it(self):
        self.assertEqual(programs.run("python", "import os\ntry:\n    os.kill(os.getppid(), 0)\n    print('reached')\n"
                                                "except PermissionError:\n    print('refused')\n"), ("refused\n", ""))

    @sandboxed
    def test_a_program_connects_to_no_unix_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as place, socket.socket(socket.AF_UNIX) as listener:
            path = os.path.join(place, "s")
            listener.bind(path)
            listener.listen()
            self.assertEqual(programs.run("python", f"import socket\ntry:\n    socket.socket(socket.AF_UNIX).connect({path!r})\n"
                                                    "    print('reached')\nexcept OSError:\n    print('refused')\n"), ("refused\n", ""))

    @confined
    def test_a_program_makes_no_connection(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertIsNone(programs.run("python", f"import socket\nsocket.create_connection(('127.0.0.1', {port}), timeout=2)\n"))
            listener.settimeout(0)
            with self.assertRaises(BlockingIOError):
                listener.accept()


class ScoreTest(unittest.TestCase):
    PROMPTS = [
        {"prompt": "write a python script that prints 3", "language": "python", "reference": "```python\nprint(3)\n```"},
        {"prompt": "write a python script that prints 4", "language": "python", "reference": "```python\nprint(2 + 2)\n```"},
        {"prompt": "write a python script that prints 5", "language": "python", "reference": "```python\nprint(5)\n```"},
        {"prompt": "write a python script that prints 6", "language": "python", "reference": "```python\nprint(6)\n```"},
    ]
    ANSWERS = {  # the same output another way, a wrong one, the wrong fence, and a fence never closed
        "write a python script that prints 3": "```py\nprint(1 + 2)\n```",
        "write a python script that prints 4": "```python\nprint(5)\n```",
        "write a python script that prints 5": "```go\nprint(5)\n```",
        "write a python script that prints 6": "```python\nprint(6)\n",
    }

    def test_an_answer_passes_on_its_output_in_a_fence_naming_its_language(self):
        rows, tally = score.score(self.PROMPTS, self.ANSWERS)
        self.assertEqual([row.split()[0] for row in rows], ["pass", "FAIL", "FAIL", "pass"])
        self.assertIn("(fence)", rows[2])
        self.assertEqual(tally, {"python": (2, 4)})

    def test_the_prompt_sets_hold_a_reference_in_each_prompts_language(self):
        counts = {}
        for name, size in (("held-out", 124), ("hello-and-counting", 105)):
            with open(os.path.join(ROOT, "series", "code", "finetune", "prompts", f"{name}.jsonl")) as file:
                records = [json.loads(line) for line in file]
            self.assertEqual(len(records), size)
            self.assertEqual(len({record["prompt"] for record in records}), size)
            for record in records:
                self.assertIsNotNone(score.program(record["reference"], record["language"]), record["prompt"])
            counts[name] = sorted({record["language"] for record in records})
        self.assertEqual(counts, {"held-out": ["go", "python", "rust", "typescript"], "hello-and-counting": ["go", "rust", "typescript"]})

    def test_a_language_without_its_toolchain_is_skipped_and_said(self):
        record = {"prompt": "write a rust program that prints 1", "language": "rust", "reference": "```rust\nfn main() {}\n```"}
        with unittest.mock.patch.object(programs, "toolchain", lambda language: None if language == "rust" else {"run": []}):
            rows, tally = score.score([record], {record["prompt"]: "```rust\nfn main() {}\n```"})
        self.assertEqual(rows, ["skip rust       (no toolchain) write a rust program that prints 1"])
        self.assertEqual(tally, {})

    def test_a_malformed_file_stops_it_with_a_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts, answers = os.path.join(tmp, "set.jsonl"), os.path.join(tmp, "answers.jsonl")
            for records, lines, says in (
                    (self.PROMPTS[:1], [{"prompt": self.PROMPTS[0]["prompt"], "result": {"text": "```py\nprint(3)\n```"}}, ""], None),
                    (self.PROMPTS[:1], [{"prompt": self.PROMPTS[0]["prompt"], "error": "out of memory"}], "has no answer"),
                    ([dict(self.PROMPTS[0], reference="print(3)")], [{"prompt": self.PROMPTS[0]["prompt"], "result": {"text": ""}}],
                     "no program fenced as python")):
                with open(prompts, "w") as file:
                    file.writelines(json.dumps(record) + "\n" for record in records)
                with open(answers, "w") as file:
                    file.writelines((json.dumps(line) if line else "") + "\n" for line in lines)
                done = subprocess.run([sys.executable, SCORE, answers, "--prompts", prompts], capture_output=True, text=True)
                with self.subTest(says):
                    if says is None:  # a blank line is no record
                        self.assertEqual(done.returncode, 0, done.stderr)
                    else:
                        self.assertNotIn("Traceback", done.stderr)
                        self.assertIn(says, done.stderr)

    def test_it_asks_the_model_for_answers_and_writes_the_tally(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts = os.path.join(tmp, "set.jsonl")
            with open(prompts, "w") as file:
                file.writelines(json.dumps(record) + "\n" for record in self.PROMPTS)
            waldo = os.path.join(tmp, "waldo")  # answers each prompt, a JSON string a line, with the program printing 3
            with open(waldo, "w") as file:
                file.write("#!/usr/bin/env python3\nimport json, sys\nfor line in sys.stdin:\n"
                           "    print(json.dumps({'prompt': json.loads(line), 'result': {'text': '```python\\nprint(3)\\n```'}}))\n")
            os.chmod(waldo, 0o755)
            done = subprocess.run([sys.executable, SCORE, "--model", "m", "--prompts", prompts, "--out", "tally.json"], cwd=tmp,
                                  env=dict(os.environ, WALDO=waldo), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(done.stdout.endswith("python 1/4\n1/4\n"), done.stdout)
            with open(os.path.join(tmp, "m.set.answers.jsonl")) as answers, open(os.path.join(tmp, "tally.json")) as tally:
                self.assertEqual(len(answers.readlines()), 4)
                self.assertEqual(json.load(tally)["languages"], {"python": {"passed": 1, "scored": 4}})


# Logs each training call (failing it for $STUB_FAIL's model), and keeps each model's runs in $STUB_LOG.models; summary
# shows them, or exits 1 for a model it hasn't; answers each prompt, a JSON string a line, with the program printing 3.
STUB = """#!/usr/bin/env python3
import json, os, sys
models = os.environ["STUB_LOG"] + ".models"
runs = json.load(open(models)) if os.path.exists(models) else {}
if sys.argv[1:3] == ["model", "train"]:
    with open(os.environ["STUB_LOG"], "a") as log:
        log.write(" ".join(sys.argv[3:]) + "\\n")
    model = sys.argv[3]
    failed = os.environ.get("STUB_FAIL") == model
    runs.setdefault(model, []).append("interrupted" if failed else "complete")
    json.dump(runs, open(models, "w"))
    sys.exit(1 if failed else 0)
elif sys.argv[1:4] == ["--json", "model", "summary"]:
    if sys.argv[4] not in runs:
        sys.exit(1)
    print(json.dumps({"runs": [{"state": state} for state in runs[sys.argv[4]]]}))
else:
    for line in sys.stdin:
        print(json.dumps({"prompt": json.loads(line), "result": {"text": "```python\\nprint(3)\\n```"}}))
"""


class FinetuneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        prompts = os.path.join(self.tmp, "prompts")
        os.makedirs(prompts)
        for name in finetune.SETS:
            with open(os.path.join(prompts, f"{name}.jsonl"), "w") as file:
                file.write(json.dumps(ScoreTest.PROMPTS[0]) + "\n")
        stub = os.path.join(self.tmp, "waldo")
        with open(stub, "w") as file:
            file.write(STUB)
        os.chmod(stub, 0o755)
        self.log = os.path.join(self.tmp, "log")
        for patch in (unittest.mock.patch.object(finetune, "PROMPTS", prompts),
                      unittest.mock.patch.dict(os.environ, {"WALDO": stub, "STUB_LOG": self.log})):
            patch.start()
            self.addCleanup(patch.stop)
        self.dir = os.path.join(self.tmp, "finetune")

    def trained(self):
        with open(self.log) as file:
            return [line.split()[0] for line in file]

    def runs(self, model, states):
        with open(self.log + ".models", "w") as file:
            json.dump({model: states}, file)

    def test_each_round_trains_from_the_last_and_is_scored(self):
        with unittest.mock.patch("builtins.print"):
            finetune.train("scratch", 2, self.dir, "/index")
        self.assertEqual(self.trained(), ["ft-scratch-r01", "ft-scratch-r02"])
        with open(os.path.join(self.dir, "scratch", "ft-scratch-r01.yaml")) as file:
            first = yaml.safe_load(file)
        with open(os.path.join(self.dir, "scratch", "ft-scratch-r02.yaml")) as file:
            second = yaml.safe_load(file)
        self.assertNotIn("base", first)  # random init
        self.assertEqual(second["base"], {"model": "ft-scratch-r01"})
        self.assertEqual(first["stages"][0]["corpora"][0], {"path": "/index/post-train/sft/python-programs-v8"})
        self.assertTrue(os.path.isfile(first["architecture"]["tokenizer"]["artifact_path"]))

    def test_more_rounds_go_on_from_the_last(self):
        with unittest.mock.patch("builtins.print"):
            finetune.train("scratch", 1, self.dir, "/index")
            finetune.train("scratch", 2, self.dir, "/index")
        self.assertEqual(self.trained(), ["ft-scratch-r01", "ft-scratch-r02"])
        os.makedirs(os.path.join(self.dir, "scores"))  # finetune.py score's, not a base
        with unittest.mock.patch("builtins.print") as printed:
            finetune.table(self.dir)
        self.assertEqual([call.args[0] for call in printed.call_args_list][1:], ["scratch  r01 1/1 1/1 own 0/0  r02 1/1 1/1 own 0/0"])

    def test_a_round_whose_training_was_cut_short_isnt_trained_again(self):
        with unittest.mock.patch.dict(os.environ, {"STUB_FAIL": "ft-scratch-r01"}), self.assertRaises(SystemExit) as stopped:
            finetune.train("scratch", 1, self.dir, "/index")
        self.assertIn("model continue ft-scratch-r01", str(stopped.exception))
        with self.assertRaises(SystemExit) as stopped:  # still interrupted: training it again would add a second run
            finetune.train("scratch", 1, self.dir, "/index")
        self.assertIn("isn't one complete run", str(stopped.exception))
        self.runs("ft-scratch-r01", ["complete"])  # as `waldo model continue` leaves it
        with unittest.mock.patch("builtins.print"):
            finetune.train("scratch", 1, self.dir, "/index")
        self.assertEqual(self.trained(), ["ft-scratch-r01"])
        self.assertTrue(os.path.exists(os.path.join(self.dir, "scratch", "ft-scratch-r01.held-out.json")))

    def test_a_base_is_named_as_round_ones_base(self):
        with unittest.mock.patch("builtins.print"):
            finetune.train("waldo-coding-3-r0003-merge-83c7752bd5bd", 1, self.dir, "rel/index")
        with open(os.path.join(self.dir, "waldo-coding-3-r0003-merge-83c7752bd5bd",
                               "ft-waldo-coding-3-r0003-merge-83c7752bd5bd-r01.yaml")) as file:
            written = yaml.safe_load(file)
        self.assertEqual(written["base"], {"model": "waldo-coding-3-r0003-merge-83c7752bd5bd"})
        self.assertEqual(written["stages"][0]["corpora"][0]["path"], os.path.abspath("rel/index/post-train/sft/python-programs-v8"))

    # --data v1 trains coding-sft-1 to 3's TypeScript, Go and Rust sets in place of v2's, under names and a folder of its own,
    # so the v2 rounds done are still found as done.
    def test_v1s_data_trains_rounds_of_its_own(self):
        base = "waldo-coding-3-r0003-merge-83c7752bd5bd"
        argv = ["finetune.py", "train", base, "--rounds", "2", "--dir", self.dir, "--index", "/index"]
        with unittest.mock.patch.dict(os.environ, {"HOME": self.tmp, "WALDO_JOIN_HOME": os.path.join(self.tmp, "join")}), \
                unittest.mock.patch("builtins.print"):
            for data in (["--data", "v1"], []):
                with unittest.mock.patch.object(sys, "argv", argv + data):
                    finetune.main()
        self.assertEqual(self.trained(), [f"ft-{base}-v1-r01", f"ft-{base}-v1-r02", f"ft-{base}-r01", f"ft-{base}-r02"])
        for folder, model, version in ((f"{base}-v1", f"ft-{base}-v1-r01", "v1"), (base, f"ft-{base}-r01", "v2")):
            with open(os.path.join(self.dir, folder, f"{model}.yaml")) as file:
                written = yaml.safe_load(file)
            self.assertEqual(written["base"], {"model": base})
            self.assertEqual([corpus["path"] for corpus in written["stages"][0]["corpora"]],
                             ["/index/post-train/sft/python-programs-v8"] +
                             [f"/index/post-train/sft/code-programs-{language}-{version}" for language in ("typescript", "go", "rust")])
        with open(os.path.join(self.dir, f"{base}-v1", f"ft-{base}-v1-r02.yaml")) as file:
            self.assertEqual(yaml.safe_load(file)["base"], {"model": f"ft-{base}-v1-r01"})
        self.assertTrue(finetune.NAME.fullmatch(f"ft-{base}-v1-r09"))

    # Per round, how many held-out TypeScript, Go and Rust answers were written in their own language, fenced as it: the
    # rows without "(fence)", Python's and skipped ones aside.
    def test_the_table_counts_answers_written_in_their_own_language(self):
        home = os.path.join(self.dir, "b")
        os.makedirs(home)
        open(os.path.join(home, "ft-b-r01.yaml"), "w").close()
        for name, (passed, scored) in zip(finetune.SETS, ((2, 5), (1, 2))):
            with open(os.path.join(home, f"ft-b-r01.{name}.json"), "w") as file:
                json.dump({"passed": passed, "scored": scored}, file)
        with open(os.path.join(home, "ft-b-r01.held-out.txt"), "w") as file:
            file.write("pass python     write a python script\n"
                       "FAIL typescript (fence) write a typescript program\n"
                       "FAIL go         write a go program\n"
                       "pass rust       write a rust program\n"
                       "skip rust       (no toolchain) write a rust program too\n"
                       "FAIL python     (fence) write another python script\n"
                       "python 1/2, typescript 0/1, go 0/1, rust 1/1\n2/5\n")
        with unittest.mock.patch("builtins.print") as printed:
            finetune.table(self.dir)
        self.assertEqual(printed.call_args_list[-1].args[0], "b  r01 2/5 1/2 own 2/3")

    def test_a_base_waldo_cant_name_a_round_for_is_refused_first(self):
        for base, data in (("Coding-3", "v2"), ("../escaped", "v2"), ("scores", "v2"), ("b" * 57, "v1"),
                           ("x-v1", "v2")):  # x-v1's rounds would be x's on v1's data
            with self.subTest(base), self.assertRaises(SystemExit):
                finetune.train(base, 9, self.dir, "/index", data)
        self.assertFalse(os.path.exists(self.dir))

    def test_one_model_is_scored_on_both_sets(self):
        with unittest.mock.patch("builtins.print") as printed:
            finetune.score_model("some-merge", self.dir)
        for name in finetune.SETS:
            with open(os.path.join(self.dir, "scores", f"some-merge.{name}.json")) as file:
                self.assertEqual(json.load(file)["passed"], 1)
        self.assertEqual(printed.call_args_list[0].args[0], "some-merge held-out: 1/1")

    # Its rounds and waldo-join's MLX python are in waldo-join's home: WALDO_JOIN_HOME, else ~/.waldo-join.
    def test_it_keeps_its_rounds_in_waldo_join_home_and_trains_with_its_python(self):
        for named in (False, True):
            with self.subTest(named=named):
                home = os.path.join(self.tmp, f"home-{named}")
                where = os.path.join(self.tmp, f"elsewhere-{named}") if named else os.path.join(home, ".waldo-join")
                os.makedirs(os.path.join(where, "baseline", "finetune", "b"))
                open(os.path.join(where, "baseline", "finetune", "b", "ft-b-r01.yaml"), "w").close()
                os.makedirs(os.path.join(where, "python", "bin"))
                os.symlink(sys.executable, os.path.join(where, "python", "bin", "python3"))
                environment = {"HOME": home, **({"WALDO_JOIN_HOME": where} if named else {})}
                with unittest.mock.patch.dict(os.environ, environment), unittest.mock.patch.object(sys, "argv", ["finetune.py", "table"]), \
                        unittest.mock.patch("builtins.print") as printed:
                    if not named:
                        os.environ.pop("WALDO_JOIN_HOME", None)
                    finetune.main()
                    path = os.environ["PATH"]
                self.assertIn("b  ", [call.args[0] for call in printed.call_args_list])
                self.assertTrue(path.startswith(os.path.join(where, "python", "bin") + os.pathsep), path)

if __name__ == "__main__":
    unittest.main()
