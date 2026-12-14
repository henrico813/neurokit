"""Tests for registering places and people, run on a fake chat app.

Each attack posts messages as a chat app reports them, then checks the
rule of the refusal or the person written.
"""

import itertools
import stat
from datetime import UTC, datetime

import pytest

from neurokit.access import register
from neurokit.access.adapter import (
    Account,
    AccountKind,
    Bot,
    ChatAppNoAnswer,
    Claim,
    Mark,
    Place,
)
from neurokit.access.people_file import load_people_file, write_people_file
from neurokit.access.register import (
    register_person,
    remove_person,
    set_places,
    set_role,
)
from neurokit.access.rules import Refusal

CODE = "K7QF-2MXD"
BOT = Bot(chat_app="fake", id="999", name="notesbot")
BOTS = Place(id="444", name="bots", parent_id="555", parent_name="home")
# No parent, and characters TOML must escape, so a write must quote it.
ALERTS = Place(
    id="445", name='Sam\'s "alerts" \\ \x7f', parent_id=None, parent_name=None
)
KIM = Account(
    id="111",
    shown_name="Kim_Name",
    kind=AccountKind.PERSON,
    created=datetime(2018, 1, 1, tzinfo=UTC),
)
SAM = Account(
    id="222", shown_name="samname", kind=AccountKind.PERSON, created=None
)
WEBHOOK = Account(
    id="333", shown_name="Kim_Name", kind=AccountKind.BOT, created=None
)
PEOPLE = """format = 2

[bot]
chat_app = "fake"
id = "999"
name = "notesbot"

[[places]]
id = "444"
name = "bots"
parent_id = "555"
parent_name = "home"
registered = 2026-12-04T19:02:11Z
"""
WITH_SAM = (
    PEOPLE
    + """
[[people]]
name = "sam"
role = "user"
id = "222"
shown_name = "samname"
registered = 2026-12-04T19:06:00Z
place = "444"
"""
)
# Kim, the only admin, sits between two users.
WITH_THREE = (
    WITH_SAM
    + """
[[people]]
name = "kim"
role = "admin"
id = "111"
shown_name = "Kim_Name"
registered = 2026-12-04T19:07:00Z
place = "444"

[[people]]
name = "lee"
role = "user"
id = "333"
shown_name = "leename"
registered = 2026-12-04T19:08:00Z
place = "444"
"""
)


def post(account, text, place=BOTS, ordinary=True):
    """Returns a message that account posts in place."""
    return Claim(
        account=account,
        place_id=place.id,
        text=text,
        ordinary=ordinary,
    )


GOOD = post(KIM, CODE)
# Each good claim, as the messages posted after the code.
GOOD_CLAIMS = {
    "same-author-twice": [GOOD, GOOD],
    "loose-code": [post(KIM, "k7qf2mxd")],
}
# Each attack, as messages posted before and after the code, and its rule.
ATTACKS = {
    "webhook": ([], [post(WEBHOOK, CODE)], "claim-from-person"),
    "second-author": ([], [post(SAM, CODE), GOOD], "claim-one-author"),
    "edited": ([], [post(KIM, CODE, ordinary=False)], "claim-ordinary"),
    "extra-words": ([], [post(KIM, f"{CODE} hi")], "claim-code-alone"),
    "old-message": ([GOOD], [], "claim-in-time"),
}


class FakeChatApp:
    """A chat app whose messages a test sets, with no network.

    ``old`` messages were posted before the mark. ``later`` messages
    appear at the first read, as if posted after the code was shown.
    ``unreadable`` places give no mark, as an encrypted room does.
    """

    chat_app = "fake"

    def __init__(self, later=(), old=(), no_answer=False, unreadable=()):
        """Keeps the messages; no_answer makes get_bot raise."""
        self.messages = list(old)
        self.later = list(later)
        self.no_answer = no_answer
        self.unreadable = set(unreadable)
        self.joined = []

    def get_bot(self):
        """Returns BOT, or raises when the chat app gives no answer."""
        if self.no_answer:
            raise ChatAppNoAnswer("the fake chat app is down", 30)
        return BOT

    def list_places(self):
        """Returns the two channels of the fake server."""
        return [BOTS, ALERTS]

    def join_place(self, place_id):
        """Notes the place in ``joined``."""
        self.joined.append(place_id)

    def mark_newest_message(self, place_id):
        """Marks the end of the message list, or None when unreadable."""
        if place_id in self.unreadable:
            return None
        return Mark(place_id=place_id, after=str(len(self.messages)))

    def read_claims(self, mark):
        """Returns every message after the mark, from any place.

        The register step, not the fake, must leave out other places.
        """
        self.messages += self.later
        self.later = []
        return self.messages[int(mark.after) :]


@pytest.fixture(autouse=True)
def fixed_code(monkeypatch):
    """Makes each registration show CODE, so a test can post it."""
    monkeypatch.setattr(register, "make_code", lambda: CODE)


def write_people_toml(tmp_path, text=PEOPLE):
    """Returns a people.toml holding text."""
    path = tmp_path / "people.toml"
    path.write_text(text)
    return path


def run_grant(path, chat_app, told, typed="Kim_Name", name=None):
    """Runs register_person with one scripted answer and a fake clock.

    Each look at the clock moves it a minute, so ten minutes pass fast.
    """
    minutes = itertools.count(step=60)
    return register_person(
        path,
        chat_app,
        name,
        lambda question: typed,
        told.append,
        lambda seconds: None,
        minutes.__next__,
    )


def run_place(path, chat_app, told):
    """Runs set_places, picking the first listed place."""
    return set_places(path, chat_app, lambda question: "1", told.append)


def run_role(path, chat_app, told):
    """Runs set_role, promoting sam with the right shown name."""
    return set_role(
        path, chat_app, "sam", "admin", lambda question: "samname", told.append
    )


class TestRegisterPerson:
    """auth grant's claim, confirmation and write."""

    @pytest.mark.parametrize(
        "later", GOOD_CLAIMS.values(), ids=GOOD_CLAIMS.keys()
    )
    def test_register_person_adds_proven_account(self, later, tmp_path):
        """A good claim adds the account as a user after the others.

        A grant must keep the people already listed, or the bot would
        lose its admin. The new person needs the account's ID and place.
        """
        path = write_people_toml(tmp_path, WITH_SAM)
        told = []

        run_grant(path, FakeChatApp(later=later), told)

        assert f"@notesbot {CODE}" in told
        people = load_people_file(path).people
        assert [person.name for person in people] == ["sam", "kim-name"]
        assert (people[1].role, people[1].id, people[1].place) == (
            "user",
            "111",
            "444",
        )

    @pytest.mark.parametrize(
        "old, later, rule", ATTACKS.values(), ids=ATTACKS.keys()
    )
    def test_register_person_refuses_each_attack(
        self, old, later, rule, tmp_path
    ):
        """Each attack ends in its rule and writes nothing.

        A claim that passes when it should not lets another account,
        a bot or an old message become the bot's user. Each line ends
        with the next step, since the run has already ended.
        """
        path = write_people_toml(tmp_path, WITH_SAM)

        result = run_grant(path, FakeChatApp(later=later, old=old), [])

        assert result.rule == rule
        assert result.line.endswith("run neurokit auth grant again")
        assert path.read_text() == WITH_SAM

    def test_register_person_timeout_names_watched_place(self, tmp_path):
        """A code posted in another place times out, naming the watched one.

        The chat app never shows that code, so the timeout line is the
        operator's only clue to where the person should have posted.
        """
        path = write_people_toml(tmp_path, WITH_SAM)
        chat_app = FakeChatApp(later=[post(KIM, CODE, ALERTS)])

        result = run_grant(path, chat_app, [])

        assert result.rule == "claim-in-time"
        assert "in #bots in home within" in result.line
        assert path.read_text() == WITH_SAM

    def test_register_person_names_only_readable_places(self, tmp_path):
        """The post line names only the places neurokit can read.

        A person who posts the code in an encrypted room waits ten
        minutes for a grant that cannot see it.
        """
        secret = '[[places]]\nid = "446"\nname = "secret"\n'
        path = write_people_toml(
            tmp_path, PEOPLE + secret + "registered = 2026-12-04T19:02:11Z\n"
        )
        told = []

        run_grant(path, FakeChatApp(later=[GOOD], unreadable={"446"}), told)

        assert told[0] == (
            "Have the person post this in #bots in home within 10 minutes:"
        )
        assert load_people_file(path).people[0].id == KIM.id

    def test_register_person_refuses_unreadable_places(self, tmp_path):
        """With no readable place, grant refuses place-readable at once.

        Otherwise the operator waits ten minutes for a code neurokit can
        never read, and the timeout line names the wrong cause.
        """
        path = write_people_toml(tmp_path, WITH_SAM)
        told = []

        result = run_grant(path, FakeChatApp(unreadable={"444"}), told)

        assert result.rule == "place-readable"
        assert path.read_text() == WITH_SAM
        assert not any(CODE in line for line in told)

    @pytest.mark.parametrize(
        "name, poster, typed, rule, shows_code",
        [
            ("sam", KIM, "Kim_Name", "person-unique", False),
            (None, SAM, "samname", "person-unique", True),
            (None, KIM, "Kim", "name-typed", True),
        ],
        ids=["taken-name", "taken-account", "mistyped-name"],
    )
    def test_register_person_refuses_before_writing(
        self, name, poster, typed, rule, shows_code, tmp_path
    ):
        """A taken name or account, or a mistyped name, writes nothing.

        One account must not map to two people. The typed name is the
        operator's only check of which account the chat app vouched for.
        """
        path = write_people_toml(tmp_path, WITH_SAM)
        told = []

        result = run_grant(
            path, FakeChatApp(later=[post(poster, CODE)]), told, typed, name
        )

        assert result.rule == rule
        assert path.read_text() == WITH_SAM
        assert (f"@notesbot {CODE}" in told) == shows_code

    def test_keeps_change_made_while_waiting(self, tmp_path):
        """A change another run writes during the wait survives.

        An owner and a friend may each run a grant at once. The later
        write must refuse, not drop the person the other run added.
        """
        path = write_people_toml(tmp_path)

        def add_sam_then_type(question):
            """Writes sam as another run would, then types the shown name."""
            path.write_text(WITH_SAM)
            return "Kim_Name"

        result = register_person(
            path,
            FakeChatApp(later=[GOOD]),
            None,
            add_sam_then_type,
            [].append,
            lambda seconds: None,
            itertools.count(step=60).__next__,
        )

        assert result.rule == "file-unchanged"
        assert path.read_text() == WITH_SAM


class TestRegisterRefusals:
    """Each operation refuses a file or chat app it cannot use."""

    @pytest.mark.parametrize("run", [run_place, run_grant, run_role])
    @pytest.mark.parametrize(
        "text, no_answer, rule",
        [
            (PEOPLE.replace('"999"', '"998"'), False, "file-for-this-bot"),
            ("format = 1\npeople = []\n", False, "format-1"),
            ("[[people]]\nname = 'sam'\nids = []\n", False, "format-1"),
            (PEOPLE + 'colour = "red"\n', False, "file-format"),
            (WITH_SAM + WITH_SAM.removeprefix(PEOPLE), False, "file-format"),
            (PEOPLE, True, "chat-app-answers"),
        ],
        ids=[
            "other-bot",
            "format-1",
            "no-format-line",
            "unknown-field",
            "repeated-person",
            "no-answer",
        ],
    )
    def test_refusal_writes_nothing_shows_no_code(
        self, run, text, no_answer, rule, tmp_path
    ):
        """Each refusal keeps the file as it was and shows no code.

        The default people file is shared by every bot on a host, so a
        rewrite of another bot's or a newer kit's file loses its people.
        """
        path = write_people_toml(tmp_path, text)
        told = []

        result = run(path, FakeChatApp(no_answer=no_answer), told)

        assert isinstance(result, Refusal)
        assert result.rule == rule
        assert path.read_text() == text
        assert not any(CODE in line for line in told)


class TestSetPlaces:
    """auth place makes the file and moves the bot between channels."""

    @pytest.mark.parametrize(
        "text, typed, place, people",
        [(None, "1", BOTS, []), (WITH_SAM, "2", ALERTS, ["sam"])],
        ids=["first-run", "moved-quoted-name"],
    )
    def test_set_places_replaces_places_keeps_people(
        self, text, typed, place, people, tmp_path
    ):
        """The picked places replace the old ones, and the people stay.

        The first run's file has no people yet and must load at the next
        start. Moving the bot must not make each person register again.
        """
        path = tmp_path / "people" / "people.toml"
        if text is not None:
            path.parent.mkdir()
            path.write_text(text)

        set_places(path, FakeChatApp(), lambda q: typed, [].append)

        written = load_people_file(path)
        (entry,) = written.places
        assert (entry.id, entry.name, entry.parent_id) == (
            place.id,
            place.name,
            place.parent_id,
        )
        assert [person.name for person in written.people] == people

    def test_written_file_readable_by_other_users(self, tmp_path):
        """The written people file has mode 0644.

        mkstemp makes a file only its owner reads, and a gateway that
        runs as another user could then load no people.
        """
        path = tmp_path / "people.toml"

        run_place(path, FakeChatApp(), [])

        assert stat.S_IMODE(path.stat().st_mode) == 0o644

    def test_set_places_joins_each_picked_place(self, tmp_path):
        """The bot joins the places the operator picks, and no others.

        A new Matrix bot is only invited to its rooms, and Hermes joins
        none for it, so a picked room it never joins stays silent.
        """
        chat_app = FakeChatApp()

        set_places(
            tmp_path / "people.toml", chat_app, lambda q: "2", [].append
        )

        assert chat_app.joined == [ALERTS.id]


class TestSetRole:
    """auth admin promotes a registered person."""

    def test_set_role_promotes_on_shown_name(self, tmp_path):
        """The stored shown name, typed exactly, makes the person an admin.

        Start refuses a bot with no admin, so the operator needs this
        way to promote a registered person.
        """
        path = write_people_toml(tmp_path, WITH_SAM)

        run_role(path, FakeChatApp(), [])

        assert load_people_file(path).people[0].role == "admin"

    def test_set_role_refuses_mistyped_shown_name(self, tmp_path):
        """A typed name that is not the stored shown name writes nothing.

        An admin can change the bot's people, so a slip must not promote
        the wrong account.
        """
        path = write_people_toml(tmp_path, WITH_SAM)

        result = set_role(
            path, FakeChatApp(), "sam", "admin", lambda q: "sam", [].append
        )

        assert result.rule == "name-typed"
        assert path.read_text() == WITH_SAM


class TestRemovePerson:
    """auth revoke removes one registered person."""

    def test_remove_person_keeps_rest_of_file(self, tmp_path):
        """Only the named person goes; the bot, places and others stay.

        The bot reads its people from this file, so removing the wrong
        entry, or losing others, takes access from people the operator
        meant to keep.
        """
        path = write_people_toml(tmp_path, WITH_THREE)
        before = load_people_file(path)

        remove_person(path, "kim")

        after = load_people_file(path)
        assert after.people == [before.people[0], before.people[2]]
        assert (after.bot, after.places) == (before.bot, before.places)

    def test_remove_person_refuses_unknown_name(self, tmp_path):
        """An unknown name refuses and keeps the file.

        A mistyped name must not report a removal that did not happen.
        """
        path = write_people_toml(tmp_path, WITH_SAM)

        result = remove_person(path, "kim")

        assert result.rule == "person-known"
        assert path.read_text() == WITH_SAM

    def test_remove_person_refuses_format_1_file(self, tmp_path):
        """A format 1 file refuses with format-1 and keeps the file.

        Every bot on a host can share a format 1 file, so a rewrite
        could take people away from another bot.
        """
        text = "format = 1\npeople = []\n"
        path = write_people_toml(tmp_path, text)

        result = remove_person(path, "sam")

        assert result.rule == "format-1"
        assert path.read_text() == text


class TestWritePeopleFile:
    """The write that ends each operation."""

    def test_write_people_file_refuses_repeated_person(self, tmp_path):
        """A person listed twice through model_copy raises and writes nothing.

        model_copy skips the model's checks. A file that lists a person
        twice does not load, so the bot would start with no people.
        """
        path = write_people_toml(tmp_path, WITH_SAM)
        loaded = load_people_file(path)
        twice = loaded.model_copy(update={"people": loaded.people * 2})

        with pytest.raises(ValueError, match="listed twice"):
            write_people_file(path, twice)

        assert path.read_text() == WITH_SAM

    def test_write_people_file_keeps_symlink(self, tmp_path):
        """A symlinked people path stays a link, and its target changes.

        An operator may keep the file in another folder, and the bot
        reads it through the link, so a write must not break the link.
        """
        target = write_people_toml(tmp_path, WITH_SAM)
        link = tmp_path / "link.toml"
        link.symlink_to(target)
        no_people = load_people_file(target).model_copy(update={"people": []})

        write_people_file(link, no_people)

        assert link.is_symlink()
        assert load_people_file(target).people == []
