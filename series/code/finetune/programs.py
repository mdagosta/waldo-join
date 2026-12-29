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
- macOS, with sandbox-exec: no network, no writes outside the scratch directory, and no reading the
  home folder outside its toolchain.
Elsewhere only the first part holds. Not covered anywhere: signals to the user's other processes (a
program can kill the scorer, or anything else of theirs), unix sockets and, on Linux, UDP, reading
other processes' command lines, and on macOS what a program leaves running outside its process group.
It limits accidents and the obvious, not a determined escape: keep it to models you'd run anyway.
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

FILES = {"python": "main.py", "typescript": "main.ts", "go": "main.go", "rust": "main.rs"}
OUTPUT_BYTES = 1 << 20
BUILD_SECONDS = 120  # a first Go build fills the cache with the standard library
BUILD_BYTES = 256 << 20  # the largest file a build may write
SYSTEM = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt", "/proc", "/sys"]
DEVICES = ["/dev/null", "/dev/zero", "/dev/random", "/dev/urandom"]  # read; /dev/null written too
PROCESSES = 512  # more than the user has running when it starts (Linux counts them all against the limit)
MEMORY_BYTES = 4 << 30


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
    """sandbox-exec's profile: no network, writes beneath writes only, and the home folder unread but for reads and writes."""
    def paths(kind, items):
        return " ".join(f'({kind} "{item}")' for item in items if '"' not in item and "\\" not in item)
    home = os.path.realpath(os.path.expanduser("~"))
    return "\n".join([
        "(version 1)", "(allow default)", "(deny network*)",
        "(deny file-write*)",
        f'(allow file-write* {paths("subpath", writes)} {paths("literal", ["/dev/null", "/dev/zero", "/dev/dtracehelper"])})',
        f'(deny file-read-data (subpath "{home}"))',
        f"(allow file-read-data {paths('subpath', [*reads, *writes])})",  # a subpath names a file too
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


def processes():
    """How many processes and threads this user is running (Linux), which RLIMIT_NPROC counts."""
    count = 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.stat(f"/proc/{pid}").st_uid == os.getuid():
                count += len(os.listdir(f"/proc/{pid}/task"))
        except OSError:
            pass
    return count


def contained(command, scratch, env, reads, writes, timeout, limit):
    """stdout and stderr of a command run in scratch under confinement(), or None if it failed, ran past timeout or wrote
    limit bytes."""
    reads, writes = [os.path.realpath(path) for path in reads], [scratch, *(os.path.realpath(path) for path in writes)]
    how = confinement()
    if how == "sandbox-exec":
        command = ["sandbox-exec", "-p", sandbox_profile(reads, writes), *command]
    adopted = adopting() and children()
    tasks = processes() + PROCESSES if adopted is not False else None

    def confine():
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        if tasks:
            resource.setrlimit(resource.RLIMIT_NPROC, (tasks, tasks))
            resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_BYTES, MEMORY_BYTES))
        if how == "landlock":
            landlock(SYSTEM + reads, writes)

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, cwd=scratch, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   preexec_fn=confine, start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)  # and anything it left running
            except ProcessLookupError:
                pass
            process.wait()
            while adopted is not False and (left := children() - adopted):  # what left the group, orphaned to this process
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
