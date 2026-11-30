from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import OperationalError

from streamlit.testing.v1 import AppTest

from spotify_recommender.library import PlaylistLibrary

ROOT = Path(__file__).resolve().parents[1]


def test_recent_suggestions_persist_and_expire_per_track(tmp_path):
    path = tmp_path / "library.db"
    library = PlaylistLibrary(path)
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    library.record_suggestions(["old", "refreshed"], now=now - timedelta(days=8))
    library.record_suggestions(["refreshed", "recent", "recent"], now=now - timedelta(days=1))
    reopened = PlaylistLibrary(path)

    assert set(reopened.recent_suggestion_ids(now=now)) == {"refreshed", "recent"}
    assert reopened.recent_suggestion_ids(now=now + timedelta(days=6)) == []
    assert reopened.recent_suggestion_ids(now=now - timedelta(days=8)) == []


def test_skip_recent_suggestions_after_starting_a_new_session(tmp_path, monkeypatch):
    path = tmp_path / "library.db"
    monkeypatch.setenv("SPOTIFY_DATASET", str(ROOT / "data/sample/spotify_tracks_sample.csv"))
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(path))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="demo_taste").click().run()
    app.checkbox(key="skip_recent_suggestions").check().run()
    app.button(key="build_playlist").click().run()
    first = set(app.session_state["playlist"]["track_id"])
    assert len(first) == 10
    assert set(PlaylistLibrary(path).recent_suggestion_ids()) == first

    reopened = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    reopened.button(key="demo_taste").click().run()
    assert not reopened.checkbox(key="skip_recent_suggestions").value
    reopened.checkbox(key="skip_recent_suggestions").check().run()
    reopened.button(key="build_playlist").click().run()
    second = set(reopened.session_state["playlist"]["track_id"])
    assert len(second) == 10
    assert first.isdisjoint(second)
    assert set(PlaylistLibrary(path).recent_suggestion_ids()) == first | second
    assert not reopened.exception


def test_empty_history_filtered_build_does_not_fall_back_to_repeats(
    tmp_path, monkeypatch, sample_tracks
):
    path = tmp_path / "library.db"
    catalog = tmp_path / "catalog.csv"
    sample_tracks.to_csv(catalog, index=False)
    monkeypatch.setenv("SPOTIFY_DATASET", str(catalog))
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(path))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="add_seed").click().run()
    app.checkbox(key="skip_recent_suggestions").check().run()
    app.button(key="build_playlist").click().run()
    original = app.session_state["playlist"]
    assert len(original) == 2
    assert any("2 of 10" in message.value for message in app.info)
    app.button(key="build_playlist").click().run()
    assert app.session_state["playlist"].empty
    assert any("0 of 10" in message.value for message in app.info)

    app.checkbox(key="skip_recent_suggestions").uncheck().run()
    app.button(key="build_playlist").click().run()
    assert app.session_state["playlist"].equals(original)
    assert not app.exception


def test_history_read_error_keeps_existing_playlist(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_DATASET", str(ROOT / "data/sample/spotify_tracks_sample.csv"))
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(tmp_path / "library.db"))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="demo_taste").click().run()
    app.button(key="build_playlist").click().run()
    original = app.session_state["playlist"]
    assert PlaylistLibrary(tmp_path / "library.db").recent_suggestion_ids() == []

    def fail(_library):
        raise OperationalError("unavailable")

    monkeypatch.setattr(PlaylistLibrary, "recent_suggestion_ids", fail)
    app.checkbox(key="skip_recent_suggestions").check().run()
    app.button(key="build_playlist").click().run()
    assert app.session_state["playlist"].equals(original)
    assert any("Could not read recent suggestions" in message.value for message in app.error)
    assert not app.exception


def test_history_write_error_warns_without_losing_the_playlist(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_DATASET", str(ROOT / "data/sample/spotify_tracks_sample.csv"))
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(tmp_path / "library.db"))

    def fail(_library, _track_ids):
        raise OperationalError("unavailable")

    monkeypatch.setattr(PlaylistLibrary, "record_suggestions", fail)
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="demo_taste").click().run()
    app.checkbox(key="skip_recent_suggestions").check().run()
    app.button(key="build_playlist").click().run()

    assert len(app.session_state["playlist"]) == 10
    assert any("suggestion history was not saved" in message.value for message in app.warning)
    assert not app.exception
