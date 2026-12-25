"""Runs commands the way the owner types them, against a temporary database."""

import io
import shlex
import sqlite3
from datetime import date, datetime

import cli.common
import main
from inventory.store import InventoryStore

TODAY = "2026-12-15"


class _Today(date):
    @classmethod
    def today(cls):
        return cls.fromisoformat(TODAY)


class CommandLine:
    """Call it with a command line that has to work. It returns what the command printed."""

    def __init__(self, database, capsys, monkeypatch):
        self.database = database
        self.store = InventoryStore(database)
        self.store.initialize()
        self._capsys = capsys
        self._monkeypatch = monkeypatch
        monkeypatch.setattr(cli.common, "date", _Today)
        self.set_clock(f"{TODAY}T15:00:00Z")

    def set_clock(self, moment):
        """Let it be this moment in UTC. The owner's calendar goes on saying ``TODAY``."""

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(moment).astimezone(tz)

        self._monkeypatch.setattr(cli.common, "datetime", Clock, raising=False)
        self._monkeypatch.setattr(InventoryStore, "_utc_now", lambda self: moment)

    def __call__(self, command, *, typed=""):
        status, output, error = self.run(command, typed=typed)
        assert (status, error) == (0, "")
        return output

    def refused(self, command, *, typed=""):
        """Run a command that has to fail and store nothing. Return its message."""
        before = self._everything_stored()
        status, _, error = self.run(command, typed=typed)
        assert status in (1, 2)
        assert error.startswith("Error: ")
        assert self._everything_stored() == before
        return error.removeprefix("Error: ").rstrip()

    def run(self, command, *, typed=""):
        """Run any command and return its exit status, its output, and its errors."""
        group, *arguments = shlex.split(command)
        return self.run_words([group, "--database", str(self.database), *arguments], typed=typed)

    def run_words(self, words, *, typed=""):
        """Run exactly these words. The environment has to say which database they are for."""
        self._monkeypatch.setattr("sys.stdin", io.StringIO(typed))
        try:
            status = main.main(words)
        except SystemExit as stopped:  # argparse ends the program when it cannot read a command
            status = stopped.code
        return status, *self._capsys.readouterr()

    def _everything_stored(self):
        connection = sqlite3.connect(self.database)
        try:
            return list(connection.iterdump())
        finally:
            connection.close()
