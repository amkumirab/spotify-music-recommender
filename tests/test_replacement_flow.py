from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest

from spotify_recommender.library import PlaylistLibrary

ROOT = Path(__file__).resolve().parents[1]


def test_replace_track_preserves_order_and_ignores_pending_controls(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_DATASET", str(ROOT / "data/sample/spotify_tracks_sample.csv"))
    library_path = tmp_path / "library.db"
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(library_path))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="demo_taste").click().run()
    app.button(key="build_playlist").click().run()
    original = app.session_state["playlist"].copy()
    settings = app.session_state["playlist_settings"].copy()
    excluded_likes = app.session_state["library_report"]["excluded_ids"]
    track_id = original.iloc[3]["track_id"]

    app.checkbox(key="use_audio_filters").check().run()
    tempo = next(slider for slider in app.slider if slider.label == "Tempo range (BPM)")
    tempo.set_value((395, 400)).run()
    app.button(key=f"replace-{track_id}").click().run()
    updated = app.session_state["playlist"].copy()
    new_id = updated.iloc[3]["track_id"]
    assert new_id not in original["track_id"].tolist()
    assert new_id not in excluded_likes
    assert len(updated) == len(original)
    pd.testing.assert_frame_equal(updated.drop(index=3), original.drop(index=3))
    assert app.session_state["playlist_settings"] == settings
    assert app.session_state["excluded_track_ids"] == []
    assert PlaylistLibrary(library_path).list_feedback() == {}

    app.button(key=f"replace-{new_id}").click().run()
    replaced_again = app.session_state["playlist"]
    assert replaced_again.iloc[3]["track_id"] not in {track_id, new_id}
    pd.testing.assert_frame_equal(replaced_again.drop(index=3), original.drop(index=3))
    app.text_input(key="playlist_name").set_value("Edited playlist").run()
    app.button(key="save_playlist").click().run()
    app.button(key="open_saved").click().run()
    assert app.session_state["playlist"]["track_id"].tolist() == (
        replaced_again["track_id"].tolist()
    )
    assert not any(button.label == "Replace track" for button in app.button)
    assert not app.exception


def test_replace_track_leaves_playlist_unchanged_when_catalog_is_exhausted(
    tmp_path, monkeypatch, sample_tracks
):
    catalog = tmp_path / "tracks.csv"
    sample_tracks.to_csv(catalog, index=False)
    monkeypatch.setenv("SPOTIFY_DATASET", str(catalog))
    monkeypatch.setenv("SPOTIFY_LIBRARY", str(tmp_path / "library.db"))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    app.button(key="add_seed").click().run()
    app.button(key="build_playlist").click().run()
    original = app.session_state["playlist"].copy()
    assert len(original) == 2
    app.button(key=f"replace-{original.iloc[0]['track_id']}").click().run()

    pd.testing.assert_frame_equal(app.session_state["playlist"], original)
    assert any("No replacement matches" in item.value for item in app.warning)
    assert not app.exception
