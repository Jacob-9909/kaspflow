"""Run a command while holding the paper daily-work lock."""
import fcntl
import os
import sys

nonblocking = sys.argv[1] == "--try"
args = sys.argv[2:] if nonblocking else sys.argv[1:]
fd = os.open(args[0], os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
except BlockingIOError:
    sys.exit(0)
os.set_inheritable(fd, True)
os.execvp(args[1], args[1:])
