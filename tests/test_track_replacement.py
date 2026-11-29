import pandas as pd

from spotify_recommender.model import ContentBasedRecommender


def test_replacement_excludes_existing_recordings_and_respects_playlist_constraints(sample_tracks):
    source = sample_tracks.iloc[[1]]

    def variant(track_id, **kwargs):
        values = {"track_name": track_id, "artists": "Artist D", "release_year": 2025}
        return source.assign(track_id=track_id, **(values | kwargs))

    tracks = pd.concat(
        [
            sample_tracks.assign(release_year=2025),
            variant("duplicate", track_name="  SUMMER LIGHT  ", artists="Artist B;Guest"),
            variant("same-artist", artists="Artist B;Guest"),
            variant("old", release_year=2020),
            variant("blocked"),
            variant("too-soft", energy=0.1),
            variant("wrong-genre", track_genre="jazz"),
            variant("new"),
        ],
        ignore_index=True,
    )
    model = ContentBasedRecommender().fit(tracks)
    replacement = model.recommend_from_tracks(
        ["a"],
        n_recommendations=1,
        max_tracks_per_artist=1,
        same_genre_only=True,
        minimum_release_year=2024,
        audio_ranges={"energy": (0.5, 0.9)},
        excluded_track_ids=["blocked"],
        retained_track_ids=["b"],
        replaced_track_ids=["c"],
    )
    assert replacement["track_id"].tolist() == ["new"]


def test_replacement_does_not_repeat_a_removed_recording(sample_tracks):
    duplicate = sample_tracks.iloc[[1]].assign(track_id="b-alt", artists="Artist B;Guest")
    model = ContentBasedRecommender().fit(pd.concat([sample_tracks, duplicate], ignore_index=True))
    replacement = model.recommend_from_tracks(
        ["a"], n_recommendations=1, same_genre_only=True, replaced_track_ids=["b"]
    )
    assert replacement.empty


def test_replacement_diversity_accounts_for_tracks_already_in_the_playlist(sample_tracks):
    similar = sample_tracks.iloc[[1]].assign(
        track_id="d", track_name="Similar sound", artists="Artist D"
    )
    model = ContentBasedRecommender().fit(pd.concat([sample_tracks, similar], ignore_index=True))
    options = {"n_recommendations": 1, "retained_track_ids": ["b"], "popularity_bias": 0}
    assert model.recommend_from_tracks(["a"], diversity=0, **options)["track_id"].tolist() == ["d"]
    assert model.recommend_from_tracks(["a"], diversity=1, **options)["track_id"].tolist() == ["c"]
