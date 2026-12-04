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
        """Starts a parser with no flags and no automatic --help.

        argparse uses the program name in the messages it builds.

        Args:
            prog: The program name that argparse uses in its messages.
        """
        super().__init__(prog=prog, add_help=False, allow_abbrev=False)

    def error(self, message: str) -> NoReturn:
        """Raises FlagError instead of printing usage and exiting.

        The message is argparse's, such as ``argument --count: expected
        one argument``.

        Args:
            message: The text argparse built for the mistake.

        Raises:
            FlagError: Always, with ``message`` as its text.
        """
        raise FlagError(message)


class FlagError(ValueError):
    """A flag mistake, worded by argparse.

    Each subcommand catches it and prints its own usage line, so argparse
    never prints one.
    """
