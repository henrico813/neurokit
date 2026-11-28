"""Runs the neurokit command as ``python -m neurokit.cli``."""

import sys

from neurokit.cli.main import main

sys.exit(main(sys.argv[1:]))
