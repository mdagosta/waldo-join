import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LOOK = os.path.join(REPO, "tools", "look.sh")

# The Mac's terminals as hc lists them: Herdr's "where" label is "<space> / <tab>".
TERMINALS = [{"address": "t2g", "where": "waldo-join mac / alice"}, {"address": "t2h", "where": "waldo-join mac / bob"},
             {"address": "t2j", "where": "waldo-join mac / carol"}, {"address": "t2k", "where": "waldo-join mac / relay"},
             {"address": "t9", "where": "waldo dev / alice"}, {"address": "t3", "agent": "bash"}]
SCREENS = {"t2g": "older\n▶ 09:58 training  u3  40%\n\n✓ 10:01 merged   coding-2 round 1 merged\n\n\n",
           "t2h": "▶ 10:00 training  u5  12% ETA 2h\n→ 10:02 waiting  for alice's u3\n",
           "t2j": "! 10:03 warning  on battery power: training paused\n",
           "t9": "not this alice\n"}


class LookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home, self.bin = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "bin")
        os.makedirs(os.path.join(self.home, ".waldo-join", "relay", "state"))
        os.makedirs(self.bin)
        with open(os.path.join(self.home, ".waldo-join", "relay", "state", "relay.log"), "w") as file:
            file.write("".join(f"relay line {number}\n" for number in range(1, 9)))
        # As this Mac's pmset -g log has them (2026-12-17 and -18), moved to today: the event padded with spaces, then a tab.
        today, yesterday = time.strftime("%Y-%m-%d"), time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
        self.log = (f"{yesterday} 23:10:02 -0600 Sleep                   \tEntering Sleep state due to 'Idle Sleep':TCPKeepAlive=active Using AC (Charge:80%) 9 secs\n"
                    f"{today} 07:27:28 -0600 Sleep                   \tEntering Sleep state due to 'Idle Sleep':TCPKeepAlive=active Using Batt (Charge:80%) 1071 secs\n"
                    f"{today} 09:02:11 -0600 Assertions              \tPID 1(launchd) Created PreventUserIdleSystemSleep\n"
                    f"{today} 09:03:00 -0600 Wake Requests           \t[*process=powerd request=Maintenance deltaSecs=7200]\n"
                    f"{today} 09:04:45 -0600 Wake                    \tDarkWake to FullWake from Deep Idle [CDNVAP] : due to Notification Using AC (Charge:80%) 1 secs\n"
                    f"{today} 10:31:57 -0600 Sleep                   \tEntering DarkWake state due to 'Clamshell Sleep':TCPKeepAlive=active Using AC (Charge:80%)\n"
                    f"{today} 10:45:19 -0600 DarkWake                \tDarkWake from Deep Idle [CDNP] : due to NUB.SPMI0Sw3IRQ nub-spmi0.0x02 rtc/SleepService Using BATT (Charge:80%) 2 secs\n"
                    f"{today} 20:21:39 -0600 Wake                    \tWake from Deep Idle [CDNVA] : due to smc.sysState.Wake(0x70070000) lid Using BATT (Charge:82%)\n")
        with open(os.path.join(self.tmp, "pmset.log"), "w") as file:
            file.write(self.log)
        self.hc(TERMINALS, SCREENS)
        self.stub("pmset", f"""
            case "$1 $2" in
              "-g log") cat {self.tmp}/pmset.log ;;
              "-g assertions") printf '%s\\n' 'Assertion status system-wide:' '   PreventUserIdleSystemSleep     1' \
                'Listed by owning process:' '   pid 412(caffeinate): [0x0001] 01:10:00 PreventSystemSleep named: "caffeinate command-line tool"' \
                '   pid 77(coreaudiod): [0x0002] 00:00:12 PreventUserIdleSystemSleep named: "audio"' ;;
              *) exit 9 ;;
            esac""")
        # du -sk as one line per path, its length for a size; a path ending in "missing" can't be read.
        self.stub("du", """
            shift
            status=0
            for path in "$@"; do
              case "$path" in
                *missing) echo "du: $path: No such file or directory" >&2; status=1 ;;
                *) printf "%s\\t%s\\n" "${#path}" "$path" ;;
              esac
            done
            exit $status""")
        self.record = os.path.join(self.home, ".waldo-join", "code-1-du.txt")
        os.makedirs(os.path.dirname(self.record), exist_ok=True)
        with open(self.record, "w") as file:
            file.write("2026-12-18 12:55 after the roll to coding-2\n5901840\t/x\n")

    # hc's terminals and each one's screen; reading one it doesn't have fails, as for a terminal closed since ls.
    def hc(self, terminals, screens):
        with open(os.path.join(self.tmp, "screens.json"), "w") as file:
            json.dump(screens, file)
        self.stub("hc", f"""
            case "$1" in
              ls) echo '{json.dumps({"terminals": terminals})}' ;;
              read) python3 -c 'import json, sys; sys.stdout.write(json.load(open(sys.argv[1]))[sys.argv[2]])' {self.tmp}/screens.json "$2" 2> /dev/null \
                || {{ echo "hc: no terminal $2" >&2; exit 1; }} ;;
              *) exit 9 ;;
            esac""")

    def stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as file:
            file.write("#!/bin/bash\n" + "\n".join(line[12:] if line.startswith(" " * 12) else line for line in body.splitlines()) + "\n")
        os.chmod(path, 0o755)

    def env(self, **more):
        mine = {name: value for name, value in os.environ.items() if name != "WALDO_JOIN_HOME"}  # not the user's own
        return dict(mine, HOME=self.home, PATH=self.bin + os.pathsep + os.environ["PATH"], **more)

    def look(self, *args):
        return subprocess.run([LOOK, *args], capture_output=True, text=True, env=self.env(), cwd=self.tmp)

    def make(self, *args):
        return subprocess.run(["make", "-s", "--no-print-directory", "-C", REPO, *args], capture_output=True, text=True, env=self.env())

    def tree(self):
        return sorted((path, os.stat(os.path.join(path, name)).st_mtime_ns, name) for path, _, names in os.walk(self.tmp) for name in names)

    def recorded(self):
        with open(self.record) as file:
            return file.read()

    def du_paths(self):
        join, paths = os.path.join(self.home, ".waldo-join"), []
        for name in ("alice", "bob", "carol"):
            home = os.path.join(join, name) if name == "alice" else os.path.join(join, "homes", name, ".waldo-join", name)
            paths += [os.path.join(home, "models"), os.path.join(home, "work")]
        return paths + ["/var/tmp/waldo-join", os.path.join(self.home, ".waldo-join", "relay", "state", "packages"), os.path.join(self.home, ".waldo", "lookaside")]

    # It's allowed by its path in Claude Code's settings, so it runs as itself, not as bash's argument.
    def test_it_runs_as_itself(self):
        self.assertTrue(os.access(LOOK, os.X_OK))

    def test_tabs_shows_each_identitys_last_two_lines_and_the_relays_log(self):
        done = self.look("tabs")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "alice\n  ▶ 09:58 training  u3  40%\n  ✓ 10:01 merged   coding-2 round 1 merged\n"
                                      "bob\n  ▶ 10:00 training  u5  12% ETA 2h\n  → 10:02 waiting  for alice's u3\n"
                                      "carol\n  ! 10:03 warning  on battery power: training paused\n"
                                      "relay\n" + "".join(f"  relay line {number}\n" for number in range(4, 9)))

    # A tab missing, blank, or closed since hc listed it, and no relay log: each says so, and the rest still show.
    def test_tabs_goes_on_past_whatever_it_cant_show(self):
        terminals = [dict(terminal, where="waldo-join mac / bobby") if terminal["address"] == "t2h" else terminal for terminal in TERMINALS]
        self.hc(terminals + [{"address": "t2x", "where": "waldo-join mac / carol"}], dict(SCREENS, t2g="\n\n  \n"))
        os.remove(os.path.join(self.home, ".waldo-join", "relay", "state", "relay.log"))
        done = self.look("tabs")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "alice\n  (nothing on screen)\n"
                                      "bob\n  (no tab named bob in a waldo-join space)\n"
                                      "carol (waldo-join mac)\n  ! 10:03 warning  on battery power: training paused\n"
                                      "carol (waldo-join mac)\n  (nothing on screen)\n"
                                      f"relay\n  (no relay log at {self.home}/.waldo-join/relay/state/relay.log)\n")

    # Two waldo-join spaces with an alice tab: both shown, each named by its space, not whichever hc lists first.
    def test_tabs_shows_every_tab_of_a_name(self):
        self.hc([{"address": "t1", "where": "waldo-join old / alice"}] + TERMINALS, dict(SCREENS, t1="an old alice\n"))
        self.assertIn("alice (waldo-join old)\n  an old alice\nalice (waldo-join mac)\n  ▶ 09:58", self.look("tabs").stdout)

    # Only a sleep, a wake or a dark wake: not "Wake Requests", nor a Sleep line that enters DarkWake (the display off,
    # the Mac still running).
    def test_sleeps_since_a_time_and_who_holds_sleep_off(self):
        done = self.look("sleeps", "09:00")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = self.log.splitlines()
        self.assertEqual(done.stdout, "\n".join([lines[4], lines[6], lines[7]]) + "\nholding sleep off now\n"
                         '  pid 412(caffeinate): [0x0001] 01:10:00 PreventSystemSleep named: "caffeinate command-line tool"\n'
                         '  pid 77(coreaudiod): [0x0002] 00:00:12 PreventUserIdleSystemSleep named: "audio"\n')
        since_midnight = self.look("sleeps").stdout
        self.assertIn(lines[1], since_midnight, "since today's midnight by default")
        self.assertNotIn(lines[0], since_midnight, "not yesterday's")
        self.assertEqual(self.look("sleeps", "9am").returncode, 2, "HH:MM only")

    # du -sk of each identity's models/ and work/, the shared store, the relay's packages and the shared cache, under a
    # heading of the time and what's happening, appended to the file and printed.
    def test_du_appends_a_reading_under_a_heading(self):
        before = [entry for entry in self.tree() if entry[2] != "code-1-du.txt"]
        done = self.look("du", "before coding-2 ends")
        self.assertEqual(done.returncode, 0, done.stderr)
        heading, *reading = done.stdout.splitlines()
        self.assertRegex(heading, r"^\d{4}-\d\d-\d\d \d\d:\d\d before coding-2 ends$")
        self.assertEqual(reading, [f"{len(path)}\t{path}" for path in self.du_paths()])
        self.assertEqual(self.recorded(), "2026-12-18 12:55 after the roll to coding-2\n5901840\t/x\n" + done.stdout)
        self.assertEqual([entry for entry in self.tree() if entry[2] != "code-1-du.txt"], before, "nothing else written")

    def test_du_reads_and_records_in_waldo_join_home_wherever_it_is(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)  # as waldo-join made it
        done = subprocess.run([LOOK, "du"], capture_output=True, text=True, env=self.env(WALDO_JOIN_HOME=elsewhere), cwd=self.tmp)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"{elsewhere}/alice/models", done.stdout)
        self.assertIn(f"{elsewhere}/relay/state/packages", done.stdout)
        self.assertIn(f"{self.home}/.waldo/lookaside", done.stdout, "waldo's cache stays in waldo's home")
        with open(os.path.join(elsewhere, "code-1-du.txt")) as file:
            self.assertEqual(file.read(), done.stdout)

    def test_tabs_reads_the_relays_log_in_waldo_join_home_wherever_it_is(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(os.path.join(elsewhere, "relay", "state"))
        with open(os.path.join(elsewhere, "relay", "state", "relay.log"), "w") as file:
            file.write("elsewhere's line\n")
        done = subprocess.run([LOOK, "tabs"], capture_output=True, text=True, env=self.env(WALDO_JOIN_HOME=elsewhere), cwd=self.tmp)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.endswith("relay\n  elsewhere's line\n"), done.stdout)

    # A path du can't read says so in the record, in its place, and the others are still read.
    def test_du_records_a_path_it_cant_read(self):
        os.makedirs(os.path.join(self.home, ".waldo-join", "relay", "state", "packages"))
        os.rename(os.path.join(self.home, ".waldo-join", "relay"), os.path.join(self.home, ".waldo-join", "relay-missing"))
        self.stub("du", """
            shift
            for path in "$@"; do
              case "$path" in
                */relay/state/packages) echo "du: $path: No such file or directory" >&2 ;;
                *) printf "%s\\t%s\\n" "${#path}" "$path" ;;
              esac
            done
            exit 1""")
        done = self.look("du")
        packages = os.path.join(self.home, ".waldo-join", "relay", "state", "packages")
        self.assertIn(f"du: {packages}: No such file or directory\n", self.recorded())
        self.assertEqual(len(done.stdout.splitlines()), 1 + 9, done.stdout)

    # A note is one line: a newline in it would write a heading and readings of its own into the record.
    def test_du_refuses_a_note_of_more_than_one_line(self):
        done = self.look("du", "real\n2020-01-01 00:00 forged\n99999999\t/forged")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.recorded(), "2026-12-18 12:55 after the roll to coding-2\n5901840\t/x\n")

    # make's variables are text, never shell or make: quotes, backticks, $(...) and $ all reach look.sh as written.
    def test_make_passes_its_variables_as_text(self):
        made = os.path.join(self.tmp, "made")
        for note in (f'x"; touch {made}; "', f"bob's run, `touch {made}`", f"$(shell touch {made})", f"$$(touch {made})"):
            done = self.make("du", f"NOTE={note}")
            self.assertFalse(os.path.exists(made), (note, done.stderr))
            self.assertTrue(self.recorded().splitlines()[-10].endswith(" " + note), self.recorded())
        self.make("du", 'NOTE=cost $5 "quoted"')
        self.assertTrue(self.recorded().splitlines()[-10].endswith(' cost $5 "quoted"'))
        self.make("heads", f"FILE=plans.md; touch {made}")
        self.make("sleeps", f"SINCE=09:00; touch {made}")
        self.assertFalse(os.path.exists(made))

    def test_heads_lists_a_files_headings_with_line_numbers(self):
        path = os.path.join(self.tmp, "plans.md")
        with open(path, "w") as file:
            file.write("# Plans\n\n## main\ntext\n### Next\n#not a heading\n```\n# a shell comment\n```\n## look\n")
        self.assertEqual(self.look("heads", path).stdout, "1:# Plans\n3:## main\n5:### Next\n10:## look\n")
        self.assertEqual(self.look("heads", "").returncode, 2, "a file to read")

    def test_reading_writes_nothing(self):
        path = os.path.join(self.tmp, "plans.md")
        with open(path, "w") as file:
            file.write("# Plans\n")
        before = self.tree()
        for args in (("tabs",), ("sleeps",), ("heads", path)):
            self.assertEqual(self.look(*args).returncode, 0)
        self.assertEqual(self.tree(), before)

    def test_an_unknown_subcommand_shows_the_usage(self):
        done = self.look("nope")
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage: look.sh tabs | sleeps [HH:MM] | du [WHAT'S HAPPENING] | heads FILE", done.stderr)


if __name__ == "__main__":
    unittest.main()
