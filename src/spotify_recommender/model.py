"""Content-based nearest-neighbour recommender."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from spotify_recommender.discovery import recording_key

AUDIO_FEATURES = [
    "danceability",
    "energy",
    "loudness",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
    "tempo",
]
UNKNOWN_GENRES = {"unclassified", "unknown", ""}
FEEDBACK_WEIGHT = 0.15

FEATURE_LABELS = {
    "danceability": "danceability",
    "energy": "energy",
    "loudness": "loudness",
    "speechiness": "speechiness",
    "acousticness": "acoustic sound",
    "instrumentalness": "instrumental feel",
    "liveness": "live feel",
    "valence": "mood",
    "tempo": "tempo",
}


class ContentBasedRecommender:
    """Recommend tracks using audio similarity, genre, and optional popularity reranking."""

    def __init__(self, genre_weight: float = 0.75) -> None:
        if genre_weight < 0:
            raise ValueError("genre_weight must be non-negative")
        self.genre_weight = genre_weight
        self.scaler = StandardScaler()
        self.genre_encoder = OneHotEncoder(handle_unknown="ignore")
        self.neighbors = NearestNeighbors(metric="cosine", algorithm="brute")
        self.tracks: pd.DataFrame | None = None
        self.matrix: sparse.csr_matrix | None = None
        self._track_positions: dict[str, int] = {}

    def fit(self, tracks: pd.DataFrame) -> ContentBasedRecommender:
        """Fit the feature transformers and nearest-neighbour index."""
        if tracks.empty:
            raise ValueError("Cannot fit the recommender with an empty dataset")

        required = set(AUDIO_FEATURES) | {
            "track_id",
            "track_name",
            "artists",
            "track_genre",
            "popularity",
        }
        missing = required.difference(tracks.columns)
        if missing:
            raise ValueError(f"Tracks are missing required columns: {sorted(missing)}")

        self.tracks = tracks.reset_index(drop=True).copy()
        audio = sparse.csr_matrix(self.scaler.fit_transform(self.tracks[AUDIO_FEATURES]))
        genre = self.genre_encoder.fit_transform(self.tracks[["track_genre"]])
        known_genre = ~self.tracks["track_genre"].isin(UNKNOWN_GENRES)
        genre = genre.multiply(known_genre.to_numpy()[:, None])
        self.matrix = sparse.hstack([audio, genre.multiply(self.genre_weight)], format="csr")
        self.neighbors.fit(self.matrix)
        self._track_positions = {
            str(track_id): position for position, track_id in enumerate(self.tracks["track_id"])
        }
        return self

    def recommend(
        self,
        track_id: str,
        n_recommendations: int = 10,
        popularity_bias: float = 0.1,
        same_genre_only: bool = False,
        diversity: float = 0.0,
        max_tracks_per_artist: int | None = None,
    ) -> pd.DataFrame:
        """Return recommendations for one track while preserving the original API."""
        return self.recommend_from_tracks(
            [track_id],
            n_recommendations=n_recommendations,
            popularity_bias=popularity_bias,
            same_genre_only=same_genre_only,
            diversity=diversity,
            max_tracks_per_artist=max_tracks_per_artist,
        )

    def recommend_from_tracks(
        self,
        track_ids: Sequence[str],
        n_recommendations: int = 10,
        popularity_bias: float = 0.1,
        same_genre_only: bool = False,
        diversity: float = 0.25,
        max_tracks_per_artist: int | None = 2,
        *,
        audio_ranges: Mapping[str, tuple[float, float]] | None = None,
        excluded_track_ids: Sequence[str] = (),
        minimum_release_year: int | None = None,
        feedback: Mapping[str, int] | None = None,
        retained_track_ids: Sequence[str] = (),
        replaced_track_ids: Sequence[str] = (),
    ) -> pd.DataFrame:
        """Recommend from a combined profile of one or more seed tracks.

        Candidate relevance is calculated against the mean seed vector. Maximum
        Marginal Relevance (MMR) then balances that relevance with result diversity.
        Explicit local ratings optionally adjust ranking without changing seed similarity.
        For playlist edits, retained tracks count toward diversity and artist limits,
        and neither retained nor replaced recordings can be suggested again.
        """
        if self.tracks is None or self.matrix is None:
            raise RuntimeError("Call fit() before recommend()")
        if isinstance(track_ids, str):
            raise TypeError("track_ids must be a sequence of track IDs, not a string")

        unique_track_ids = list(dict.fromkeys(str(track_id) for track_id in track_ids))
        if not unique_track_ids:
            raise ValueError("Select at least one seed track")

        unknown = [
            track_id for track_id in unique_track_ids if track_id not in self._track_positions
        ]
        if unknown:
            raise KeyError(f"Unknown track_id: {unknown[0]}")
        if n_recommendations < 1:
            raise ValueError("n_recommendations must be at least 1")
        if not 0 <= popularity_bias <= 1:
            raise ValueError("popularity_bias must be between 0 and 1")
        if not 0 <= diversity <= 1:
            raise ValueError("diversity must be between 0 and 1")
        if max_tracks_per_artist is not None and max_tracks_per_artist < 1:
            raise ValueError("max_tracks_per_artist must be at least 1")
        if isinstance(excluded_track_ids, str):
            raise TypeError("excluded_track_ids must be a sequence, not a string")

        source_positions = [self._track_positions[track_id] for track_id in unique_track_ids]
        sources = self.tracks.iloc[source_positions]
        profile = sparse.csr_matrix(self.matrix[source_positions].mean(axis=0))
        eligible = ~self.tracks["track_id"].isin([*unique_track_ids, *excluded_track_ids])
        if minimum_release_year is not None:
            years = pd.to_numeric(
                self.tracks.get("release_year", pd.Series(index=self.tracks.index, dtype=float)),
                errors="coerce",
            )
            eligible &= years.ge(minimum_release_year)
        if same_genre_only:
            eligible &= self.tracks["track_genre"].isin(
                set(sources["track_genre"]) - UNKNOWN_GENRES
            )
        for feature, bounds in (audio_ranges or {}).items():
            if feature not in {"energy", "valence", "tempo"}:
                raise ValueError(f"Unsupported audio range: {feature}")
            low, high = bounds
            ceiling = 400 if feature == "tempo" else 1
            if not np.isfinite([low, high]).all() or not 0 <= low <= high <= ceiling:
                raise ValueError(f"Invalid range for {feature}: {bounds}")
            eligible &= self.tracks[feature].between(low, high)
        eligible_positions = np.flatnonzero(eligible.to_numpy())
        retained = [
            self._track_positions[track_id]
            for track_id in dict.fromkeys(retained_track_ids)
            if track_id in self._track_positions
        ]
        artist_counts = Counter(
            self._primary_artist(artist) for artist in self.tracks["artists"].iloc[retained]
        )
        if retained_track_ids or replaced_track_ids:
            eligible_positions = self._filter_replacements(
                self.tracks,
                eligible_positions,
                [*retained_track_ids, *replaced_track_ids],
                artist_counts,
                max_tracks_per_artist,
            )
        eligible_vectors = self.matrix[eligible_positions]
        similarities = (
            cosine_similarity(profile, eligible_vectors).ravel()
            if len(eligible_positions) else np.array([])
        )
        adjustment = (
            self._feedback_adjustment(self.matrix, eligible_vectors, feedback)
            if feedback and len(eligible_positions) else np.zeros_like(similarities)
        )
        pool_size = min(len(eligible_positions), max(200, n_recommendations * 30))
        order = np.argsort(-(similarities + adjustment), kind="stable")[:pool_size]
        candidates = self.tracks.iloc[eligible_positions[order]].copy()
        candidates["_matrix_position"] = candidates.index.astype(int)
        candidates["similarity"] = similarities[order]

        popularity = candidates["popularity"].clip(0, 100) / 100
        candidates["score"] = (1 - popularity_bias) * candidates[
            "similarity"
        ] + popularity_bias * popularity + adjustment[order]
        candidates = candidates.sort_values("score", ascending=False).drop_duplicates(
            subset=["track_name", "artists"], keep="first"
        )
        candidates = self._select_diverse(
            candidates,
            n_recommendations=n_recommendations,
            diversity=diversity,
            max_tracks_per_artist=max_tracks_per_artist,
            retained=retained,
            artist_counts=artist_counts,
        )
        candidates["similarity"] = candidates["similarity"].clip(0, 1)
        candidates["reason"] = [
            self._explain_sources(sources, row) for _, row in candidates.iterrows()
        ]

        columns = [
            "track_id",
            "track_name",
            "artists",
            "track_genre",
            "popularity",
            "similarity",
            "score",
            "reason",
        ]
        return candidates[columns].reset_index(drop=True)

    def _filter_replacements(
        self,
        tracks: pd.DataFrame,
        eligible: np.ndarray,
        used_track_ids: Sequence[str],
        artist_counts: Counter[str],
        max_tracks_per_artist: int | None,
    ) -> np.ndarray:
        used = set(used_track_ids)
        used_positions = [
            self._track_positions[track_id]
            for track_id in used
            if track_id in self._track_positions
        ]
        recording_columns = ["track_name", "artists"]
        blocked_recordings = {
            recording_key(row.track_name, row.artists)
            for row in tracks.iloc[used_positions][recording_columns].itertuples(index=False)
        }
        allowed = [
            row.track_id not in used
            and (
                max_tracks_per_artist is None
                or artist_counts[self._primary_artist(row.artists)] < max_tracks_per_artist
            )
            and recording_key(row.track_name, row.artists) not in blocked_recordings
            for row in tracks.iloc[eligible][["track_id", *recording_columns]]
            .itertuples(index=False)
        ]
        return eligible[np.asarray(allowed, dtype=bool)]

    def _feedback_adjustment(
        self,
        matrix: sparse.csr_matrix,
        candidates: sparse.csr_matrix,
        feedback: Mapping[str, int],
    ) -> np.ndarray:
        """Compare against at most two profiles, not every rated track per candidate."""
        adjustment = np.zeros(candidates.shape[0])
        for direction in (1, -1):
            positions = [
                self._track_positions[track_id]
                for track_id, rating in sorted(feedback.items())
                if rating == direction and track_id in self._track_positions
            ]
            if positions:
                profile = sparse.csr_matrix(matrix[positions].mean(axis=0))
                similarity = cosine_similarity(profile, candidates).ravel().clip(0, 1)
                adjustment += direction * FEEDBACK_WEIGHT * similarity
        return adjustment

    def _select_diverse(
        self,
        candidates: pd.DataFrame,
        n_recommendations: int,
        diversity: float,
        max_tracks_per_artist: int | None,
        retained: Sequence[int],
        artist_counts: Counter[str],
    ) -> pd.DataFrame:
        """Select candidates with Maximum Marginal Relevance and an artist cap."""
        if candidates.empty or self.matrix is None:
            return candidates.head(0)

        positions = candidates["_matrix_position"].astype(int).to_list()
        pairwise_similarity = cosine_similarity(self.matrix[positions])
        retained_similarity = (
            cosine_similarity(self.matrix[positions], self.matrix[list(retained)])
            .max(axis=1)
            .clip(0, 1)
            if retained else np.zeros(len(positions))
        )
        selected: list[int] = []

        while len(selected) < min(n_recommendations, len(candidates)):
            eligible: list[int] = []
            for index, candidate in candidates.iterrows():
                local_index = candidates.index.get_loc(index)
                if local_index in selected:
                    continue
                artist = self._primary_artist(str(candidate["artists"]))
                if (
                    max_tracks_per_artist is not None
                    and artist_counts.get(artist, 0) >= max_tracks_per_artist
                ):
                    continue
                eligible.append(local_index)

            if not eligible:
                break

            def mmr_score(index: int) -> float:
                relevance = float(candidates.iloc[index]["score"])
                redundancy = max(
                    (float(pairwise_similarity[index, chosen]) for chosen in selected),
                    default=0.0,
                )
                return (1 - diversity) * relevance - diversity * max(
                    retained_similarity[index], redundancy
                )

            best = max(eligible, key=mmr_score)
            selected.append(best)
            artist = self._primary_artist(str(candidates.iloc[best]["artists"]))
            artist_counts[artist] = artist_counts.get(artist, 0) + 1

        return candidates.iloc[selected].copy()

    @staticmethod
    def _primary_artist(artists: str) -> str:
        return artists.split(";", maxsplit=1)[0].strip().casefold()

    def _explain_sources(self, sources: pd.DataFrame, candidate: pd.Series) -> str:
        if len(sources) == 1:
            return self._explain(sources.iloc[0], candidate)

        source_values = self.scaler.transform(sources[AUDIO_FEATURES])
        candidate_values = self.scaler.transform(
            pd.DataFrame([candidate[AUDIO_FEATURES].to_dict()])
        )[0]
        differences = np.abs(source_values - candidate_values)
        closest_source_index = int(np.argmin(differences.mean(axis=1)))
        closest_source = sources.iloc[closest_source_index]
        closest_features = np.argsort(differences[closest_source_index])[:2]
        reasons = [FEATURE_LABELS[AUDIO_FEATURES[index]] for index in closest_features]
        if candidate["track_genre"] in set(sources["track_genre"]) - UNKNOWN_GENRES:
            reasons.insert(0, f"selected {candidate['track_genre']} genre")
        return f"Matches {closest_source['track_name']} on " + ", ".join(reasons)

    def _explain(self, source: pd.Series, candidate: pd.Series) -> str:
        source_values = self.scaler.transform(pd.DataFrame([source[AUDIO_FEATURES].to_dict()]))[0]
        candidate_values = self.scaler.transform(
            pd.DataFrame([candidate[AUDIO_FEATURES].to_dict()])
        )[0]
        differences = np.abs(source_values - candidate_values)
        closest = np.argsort(differences)[:2]
        reasons = [FEATURE_LABELS[AUDIO_FEATURES[index]] for index in closest]
        if (
            source["track_genre"] == candidate["track_genre"]
            and source["track_genre"] not in UNKNOWN_GENRES
        ):
            reasons.insert(0, f"same {source['track_genre']} genre")
        return "Similar " + ", ".join(reasons)
