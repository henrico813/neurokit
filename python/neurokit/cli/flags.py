"""The argparse parser that ``run`` and ``serve`` read their flags with.

``neurokit health`` never imports this module, so it never loads
argparse.
"""

import argparse
from typing import NoReturn


class FlagParser(argparse.ArgumentParser):
    """Parses one subcommand's flags and raises FlagError on a mistake.

    It prints nothing and never exits, so each subcommand prints its
    own usage line. Only whole flag names match: ``--name`` never reads
    as ``--name-prefix``.
    """

    def __init__(self, prog: str) -> None:
        """Starts a parser with no flags and no automatic --help."""

        super().__init__(prog=prog, add_help=False, allow_abbrev=False)

    def error(self, message: str) -> NoReturn:
        """Raises FlagError instead of printing usage and exiting.

        The message is argparse's, such as ``argument --count: expected
        one argument``.
        """

        raise FlagError(message)


class FlagError(ValueError):
    """A flag mistake, worded by argparse."""
