"""Starts the installed hook. The first argument only marks the entry in Claude Code's
settings as ours."""

import sys

from revocamen.hook import run

run(sys.argv[2:])
