"""Serialize the copy and link phases within one checkout."""
import fcntl
import os
import pathlib
import sys
import time


def acquire(fd, timeout=120):
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(remaining, 0.1))


def main():
    repo = pathlib.Path(sys.argv[1]).resolve()
    script = sys.argv[2]
    function = {"install.sh": "install_locked", "sync.sh": "sync_locked"}[script]
    # Lock an existing, stable checkout file. No lock pathname to remove,
    # no stale PID or directory after interruption, and no external flock CLI.
    fd = os.open(repo / "sync.sh", os.O_RDONLY)
    if not acquire(fd):
        os.close(fd)
        print("Another install or sync is still running in this checkout. "
              "Wait for it to finish (or stop that run if it is stuck), then try again.",
              file=sys.stderr)
        return 1
    # The shell inherits the locked descriptor across exec, even if the
    # original Python process disappears during the copy. The kernel releases
    # the lock when the run and its copy children close their descriptors.
    os.set_inheritable(fd, True)
    os.execvp("bash", ["bash", "-c", 'source "$1"; shift; ' + function + ' "$@"',
                       "minnows-locked", str(repo / script), *sys.argv[3:]])


if __name__ == "__main__":
    raise SystemExit(main())
