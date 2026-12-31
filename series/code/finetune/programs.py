#!/usr/bin/env python3
"""Runs a short program in Python, TypeScript, Go or Rust, as the fine-tuning checks run a model's answer.

run(language, source) builds the program if its language compiles, runs it, and gives its stdout and
stderr, or None if it didn't build, failed, ran too long or wrote too much. toolchain(language) is None
where the language isn't installed, and the checks skip it.

This runs code a model wrote. Each program gets an empty scratch directory, a timeout (its whole
process group is killed), 1 MB of output, and an environment of PATH, LANG, and HOME and TMPDIR in
the scratch directory, so none of the user's credentials. On top of that, where the platform allows
(confinement()):
- Linux, with Landlock: it reads only the system's directories, its toolchain's own files and the
  scratch directory, writes only the scratch directory (and /dev/null), and makes no TCP connection;
  it starts at most PROCESSES more processes and maps at most MEMORY_BYTES privately; and anything it leaves
  running when it ends, in its process group or not, is killed.
- macOS, with sandbox-exec, from a profile that denies all it doesn't allow: no network or unix
  sockets, no reading files' contents but beneath the system's paths (MAC_SYSTEM), its toolchain
  and the scratch directory (any file's name, size and dates still), no writes outside the scratch
  directory (and /dev/null), no devices but a few, no signals but to itself and what it started,
  and none of the system's services but a few (no Apple Events, so no driving another app); it
  starts at most PROCESSES more processes; its processes, followed by parent every WATCH_SECONDS,
  are stopped once they hold MEMORY_BYTES and killed when it ends, and each thread of theirs is sent
  SIGXCPU after the phase's timeout in CPU time.
Elsewhere only the first part holds. Not covered: on Linux, signals to the user's other processes (a
program can kill the scorer, or anything else of theirs), unix sockets and UDP; reading other
processes' command lines; and on macOS, a process the following misses: one orphaned before any
look (as a double fork's grandchild, if its middle process ends fast), or forked during the final
kill. It runs on under the sandbox, and SIGXCPU stops it only if it doesn't ignore the signal (a Go
program does), each thread on its own count; if it writes into the scratch directory as that's
removed, the scoring run can end.
It limits accidents, not a determined escape: keep it to models you'd run anyway.
"""
import atexit
import ctypes
import functools
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

FILES = {"python": "main.py", "typescript": "main.ts", "go": "main.go", "rust": "main.rs"}
OUTPUT_BYTES = 1 << 20
BUILD_SECONDS = 120  # a first Go build fills the cache with the standard library
BUILD_BYTES = 256 << 20  # the largest file a build may write
SYSTEM = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt", "/proc", "/sys"]
DEVICES = ["/dev/null", "/dev/zero", "/dev/random", "/dev/urandom"]  # read; /dev/null written too
# What every program on macOS reads: the system, Homebrew's /opt, the time zones /etc/localtime names, /bin/sh's choice of
# shell, and the command line tools, where the linker cc runs is.
MAC_SYSTEM = ["/System", "/usr", "/bin", "/sbin", "/opt", "/private/etc", "/private/var/db/timezone", "/private/var/select",
              "/private/var/db/xcode_select_link", "/Library/Developer"]
PROCESSES = 512  # more than the user has running when it starts (the limit counts them all)
MEMORY_BYTES = 4 << 30
MEMORY_RLIMIT = sys.platform.startswith("linux")  # macOS doesn't hold a process to RLIMIT_DATA: its memory is followed
WATCH_SECONDS = 0.1
# The system services a program may look up on macOS: users and groups, logging, temporary directories, notifications.
SERVICES = ["com.apple.system.opendirectoryd.libinfo", "com.apple.system.logger", "com.apple.logd", "com.apple.bsd.dirhelper",
            "com.apple.system.notification_center"]


def output(command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


@functools.cache
def toolchain(language):
    """How a program in this language is built and run here, and the directories its tools read; None if it isn't installed."""
    if language == "python":
        return {"run": [sys.executable, "-I", FILES[language]], "reads": [sys.base_prefix, sys.prefix]}
    tool = {"typescript": "node", "go": "go", "rust": "rustc"}[language]
    found = shutil.which(tool)
    if not found:
        return None
    if language == "typescript":  # Node strips the types itself, and is one file
        node = os.path.realpath(found)
        return {"run": [node, FILES[language]], "reads": [node]}
    if language == "go":
        root = output([found, "env", "GOROOT"])
        return {"build": [os.path.join(root, "bin", "go"), "build", "-o", "main", FILES[language]], "run": ["./main"], "reads": [root],
                "env": {"GOCACHE": go_cache(), "GOTOOLCHAIN": "local", "GOPROXY": "off", "GOENV": "off", "CGO_ENABLED": "0"},
                "writes": [go_cache()]}
    sysroot = output([found, "--print", "sysroot"])  # the real rustc, not rustup's proxy, which reads ~/.rustup
    # rustc, its libraries and the standard library's: the sysroot can be a prefix shared with other things, as ~/.local
    lib = os.path.join(sysroot, "lib")
    libraries = [os.path.join(lib, name) for name in os.listdir(lib) if name.startswith("lib") and (".so" in name or name.endswith(".dylib"))]
    # As the Mac's first scorer built it, so scores stay comparable: edition 2015 and a debug build, where overflow panics.
    return {"build": [os.path.join(sysroot, "bin", "rustc"), "-o", "main", FILES[language]], "run": ["./main"],
            "reads": [os.path.join(sysroot, "bin", "rustc"), os.path.join(lib, "rustlib"), *libraries]}


@functools.cache
def go_cache():
    """One build cache for every Go program a process builds, so the standard library is built once; written only while building."""
    cache = os.path.realpath(tempfile.mkdtemp(prefix="go-cache-"))
    atexit.register(shutil.rmtree, cache, True)
    return cache


@functools.cache
def confinement():
    """What confines a program here, beyond its scratch directory, environment and limits: landlock, sandbox-exec, or None."""
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    if sys.platform.startswith("linux") and landlock_abi() >= 1:
        return "landlock"
    return None


def landlock_abi():
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.syscall(444, None, ctypes.c_size_t(0), 1)  # landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION)


def landlock(reads, writes):
    """Confines this process and its children: reads beneath reads and writes (directories or files), writes beneath writes,
    the devices, and no TCP connect or bind."""
    libc = ctypes.CDLL(None, use_errno=True)
    abi = landlock_abi()
    every = (1 << 13) - 1 | (1 << 13 if abi >= 2 else 0) | (1 << 14 if abi >= 3 else 0)  # each right up to truncate
    read, write_file = 1 | 4 | 8, 2  # execute, read file, read dir; write file
    on_files = 1 | 2 | 4 | (1 << 14 if abi >= 3 else 0)  # the rights a rule on a file may hold: execute, write, read, truncate

    class Ruleset(ctypes.Structure):
        _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64)]

    class PathBeneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed", ctypes.c_uint64), ("fd", ctypes.c_int32)]

    attr = Ruleset(every, 3 if abi >= 4 else 0)  # bind and connect over TCP, handled and allowed for no port
    ruleset = libc.syscall(444, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(Ruleset) if abi >= 4 else 8), 0)
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    rules = [(path, read) for path in reads + DEVICES] + [("/dev/null", read | write_file)] + [(path, every) for path in writes]
    for path, allowed in rules:
        if not os.path.exists(path):
            continue
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        if not os.path.isdir(path):
            allowed &= on_files
        if libc.syscall(445, ruleset, 1, ctypes.byref(PathBeneath(allowed, fd)), 0) < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}")
        os.close(fd)
    if libc.prctl(38, 1, 0, 0, 0) < 0 or libc.syscall(446, ruleset, 0) < 0:  # PR_SET_NO_NEW_PRIVS, then landlock_restrict_self
        raise OSError(ctypes.get_errno(), "landlock_restrict_self")


def sandbox_profile(reads, writes):
    """sandbox-exec's profile, denying what it doesn't allow: running programs, signals and process information within the
    sandbox, the system's settings, SERVICES, reads beneath MAC_SYSTEM, reads, writes and a few devices, any file's
    metadata, and writes beneath writes."""
    def paths(kind, items):
        return " ".join(f'({kind} "{item}")' for item in items if '"' not in item and "\\" not in item)
    devices = [*DEVICES, "/dev/dtracehelper"]  # dyld registers a program's probes there
    literals = ["/", *devices]  # the root itself, not beneath it: every program lists it
    # Xcode's, if it's the one selected, and what its toolchain loads beside it
    link = "/private/var/db/xcode_select_link"
    developer = [os.path.dirname(os.path.realpath(link))] if os.path.lexists(link) else []
    return "\n".join([
        "(version 1)", "(deny default)",
        "(allow process-fork process-exec file-map-executable sysctl-read)",
        "(allow signal (target same-sandbox))",
        "(allow process-info* (target same-sandbox))",
        f"(allow mach-lookup {paths('global-name', SERVICES)})",
        '(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))',
        "(allow file-read-metadata)",
        f"(allow file-read* {paths('subpath', [*MAC_SYSTEM, *developer, *reads, *writes, '/dev/fd'])} {paths('literal', literals)})",  # a subpath names a file too
        f"(allow file-write* {paths('subpath', [*writes, '/dev/fd'])} {paths('literal', ['/dev/null', '/dev/dtracehelper'])})",
        '(allow file-ioctl (literal "/dev/dtracehelper"))',
    ])


@functools.cache
def adopting():
    """On Linux, makes this process the one that inherits whatever its children's children leave orphaned, so a program that
    leaves its process group (setsid) can still be found and killed."""
    if sys.platform.startswith("linux"):
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
        return True
    return False


def children():
    """The pids whose parent is this process, from /proc."""
    found = set()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/stat") as file:
                if int(file.read().rsplit(")", 1)[1].split()[1]) == os.getpid():
                    found.add(int(pid))
        except (OSError, IndexError, ValueError):
            pass
    return found


def listed():
    """How many processes this user is running, by ps."""
    found = subprocess.run(["ps", "-A", "-o", "ruid="], capture_output=True, text=True, check=True).stdout.split()
    return found.count(str(os.getuid()))


def processes():
    """How many processes this user is running, which RLIMIT_NPROC counts: on Linux, with their threads."""
    if not os.path.isdir("/proc"):
        return listed()
    count = 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.stat(f"/proc/{pid}").st_uid == os.getuid():
                count += len(os.listdir(f"/proc/{pid}/task"))
        except OSError:
            pass
    return count


def follow(root, seen):
    """Adds to seen, pid: start, each process now descending from root or from one seen, though it left the process group
    or its parent ended, by ps; and gives the bytes the ones still running hold in memory."""
    table = {}
    for line in subprocess.run(["ps", "-A", "-o", "pid=,ppid=,rss=,lstart="], capture_output=True, text=True,
                               check=True).stdout.splitlines():
        pid, ppid, rss, start = line.split(None, 3)
        table[int(pid)] = int(ppid), int(rss) * 1024, start
    if root in table:
        seen.setdefault(root, table[root][2])
    while found := {pid: start for pid, (ppid, _, start) in table.items()
                    if pid not in seen and ppid in table and seen.get(ppid) == table[ppid][2]}:
        seen.update(found)
    return sum(rss for pid, (_, rss, start) in table.items() if seen.get(pid) == start)


def wait(process, timeout, seen):
    """process's exit code, or None once it runs past timeout, or holds MEMORY_BYTES where no rlimit stops it; seen, if not
    None, follows its processes meanwhile."""
    end = time.monotonic() + timeout
    watching = seen is not None or not MEMORY_RLIMIT
    while (left := end - time.monotonic()) > 0:
        try:
            return process.wait(timeout=min(left, WATCH_SECONDS) if watching else left)
        except subprocess.TimeoutExpired:
            if watching and follow(process.pid, seen if seen is not None else {}) >= MEMORY_BYTES:
                return None
    return None


def kill(seen):
    """Kills each process in seen still running, as ps last saw it started, and reaps it if it's this process's."""
    for line in subprocess.run(["ps", "-A", "-o", "pid=,lstart="], capture_output=True, text=True, check=True).stdout.splitlines():
        pid, start = line.split(None, 1)
        if seen.get(int(pid)) == start:
            try:
                os.kill(int(pid), signal.SIGKILL)
                os.waitpid(int(pid), 0)
            except (ProcessLookupError, ChildProcessError):
                pass


def contained(command, scratch, env, reads, writes, timeout, limit):
    """stdout and stderr of a command run in scratch under confinement(), or None if it failed, ran past timeout or wrote
    limit bytes."""
    reads, writes = [os.path.realpath(path) for path in reads], [scratch, *(os.path.realpath(path) for path in writes)]
    how = confinement()
    if how == "sandbox-exec":
        command = ["sandbox-exec", "-p", sandbox_profile(reads, writes), *command]
    adopted = children() if adopting() else None
    tasks, most = processes() + PROCESSES, resource.getrlimit(resource.RLIMIT_NPROC)[1]
    tasks = tasks if most == resource.RLIM_INFINITY else min(tasks, most)

    seen = None if adopted is not None else {}  # where nothing adopts what leaves the group, its processes are followed

    def confine():
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        if seen is not None:  # for what escapes the following; where processes are adopted, a parallel answer keeps its score
            resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 1))
        resource.setrlimit(resource.RLIMIT_NPROC, (tasks, tasks))
        if MEMORY_RLIMIT:
            resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_BYTES, MEMORY_BYTES))
        if how == "landlock":
            landlock(SYSTEM + reads, writes)

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, cwd=scratch, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   preexec_fn=confine, start_new_session=True)
        try:
            code = wait(process, timeout, seen)
        finally:
            if seen is not None:
                follow(process.pid, seen)
            try:
                os.killpg(process.pid, signal.SIGKILL)  # and anything it left running
            except ProcessLookupError:
                pass
            except PermissionError:  # macOS's answer for a group holding only its ended, unreaped leader
                if process.poll() is None:
                    raise
            if seen is not None:
                kill(seen)
            process.wait()
            while adopted is not None and (left := children() - adopted):  # what left the group, orphaned to this process
                for pid in left:
                    try:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                    except (ProcessLookupError, ChildProcessError):
                        pass
        if code != 0 or os.fstat(out.fileno()).st_size >= limit:  # cut off at the limit, even if it carried on
            return None
        out.seek(0)
        err.seek(0)
        return out.read().decode(errors="replace"), err.read().decode(errors="replace")


def run(language, source, timeout=10):
    """The program's stdout and stderr, or None if it didn't build, failed, ran past timeout seconds or wrote over OUTPUT_BYTES."""
    chain = toolchain(language)
    with tempfile.TemporaryDirectory(prefix="answer-") as scratch:
        scratch = os.path.realpath(scratch)
        with open(os.path.join(scratch, FILES[language]), "w") as file:
            file.write(source)
        tools = [os.path.dirname(chain["build" if "build" in chain else "run"][0]), "/usr/bin", "/bin"]
        env = {"PATH": os.pathsep.join(tools), "HOME": scratch, "TMPDIR": scratch, "LANG": "C.UTF-8"}
        if "build" in chain and contained(chain["build"], scratch, dict(env, **chain.get("env", {})), chain["reads"],
                                          chain.get("writes", []), BUILD_SECONDS, BUILD_BYTES) is None:
            return None
        return contained(chain["run"], scratch, env, chain["reads"], [], timeout, OUTPUT_BYTES)
