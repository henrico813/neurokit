"""Checks the README and docs pages so they stay readable on phones.

The Go check this ports ran in the Go CI job; the python job runs it
now. Long paragraphs, wide code lines and tables are hard to follow
on a phone, so the limits apply per line: each paragraph or list item
must stay on one line.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PAGES = [REPO_ROOT / "README.md"] + sorted((REPO_ROOT / "docs").rglob("*.md"))
PAGE_IDS = [p.relative_to(REPO_ROOT).as_posix() for p in PAGES]
# This page copies each command's --help and example, so its code lines may
# pass 50 characters.
HELP_COPY_PAGE = REPO_ROOT / "docs" / "reference" / "cli.md"

# A bold label such as "**Ends.**" ends a sentence too.
SENTENCE_END = re.compile(r"[.!?]\**(\s|$)")
LIST_ITEM = re.compile(r"^(- |\d+\. )")


class TestDocs:
    """The pages a new author reads first."""

    @pytest.mark.parametrize("page", PAGES, ids=PAGE_IDS)
    def test_docs_fit_on_a_phone(self, page: Path) -> None:
        """Each page keeps the limits that make it readable on a phone.

        An author reads these pages on a phone while building a first
        tool, and a wrapped paragraph or a wide code line hides the
        rule it states. This test carries the limits the Go docs test
        set at v0.1.0.
        """
        failures = []
        in_code = False
        prev_prose = False
        text = page.read_text(encoding="utf-8")
        for number, line in enumerate(text.split("\n"), 1):
            is_prose = (
                not in_code
                and line != ""
                and not line.startswith("```")
                and not line.startswith("#")
                and not line.startswith("|")
            )
            at = f"{page.relative_to(REPO_ROOT)}:{number}: "
            if line.startswith("```"):
                in_code = not in_code
            elif in_code and len(line) > 50 and page != HELP_COPY_PAGE:
                failures.append(
                    f"{at}code line has {len(line)} characters; limit 50"
                )
            elif line.startswith("|") and not in_code:
                failures.append(f"{at}table; use a list instead")
            elif is_prose and prev_prose and not LIST_ITEM.match(line):
                failures.append(
                    f"{at}paragraph continues from the line above; keep it on one line"
                )
            elif is_prose and (
                len(SENTENCE_END.findall(line)) > 3 or len(line.split()) > 60
            ):
                failures.append(
                    f"{at}paragraph has {len(SENTENCE_END.findall(line))} "
                    f"sentences and {len(line.split())} words; "
                    "limit 3 and 60"
                )
            prev_prose = is_prose

        assert not failures, "\n".join(failures)
