import sqlite3

import pytest
from fastapi import HTTPException

from app.services.app_upload import _carry_sqlite_databases


def test_sqlite_state_survives_upgrade(tmp_path):
    previous = tmp_path / 'previous'
    staged = tmp_path / 'staged'
    previous.mkdir()
    staged.mkdir()
    with sqlite3.connect(previous / 'travel_reminder.sqlite3') as db:
        db.execute('CREATE TABLE settings (key TEXT, value TEXT)')
        db.execute('INSERT INTO settings VALUES (?, ?)', ('qweather_host', 'example.qweatherapi.com'))
    _carry_sqlite_databases(previous, staged)
    with sqlite3.connect(staged / 'travel_reminder.sqlite3') as db:
        assert db.execute('SELECT value FROM settings').fetchone()[0] == 'example.qweatherapi.com'
    assert (staged / 'travel_reminder.sqlite3').stat().st_mode & 0o777 == 0o600


def test_upgrade_refuses_to_overwrite_database(tmp_path):
    previous = tmp_path / 'previous'
    staged = tmp_path / 'staged'
    previous.mkdir()
    staged.mkdir()
    (previous / 'travel_reminder.sqlite3').touch()
    (staged / 'travel_reminder.sqlite3').touch()
    with pytest.raises(HTTPException):
        _carry_sqlite_databases(previous, staged)
