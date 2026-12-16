"""Tests for MusicBrainz tagger, Picard CLI command builder, and full EchoDrop pipeline."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from mutagen.flac import FLAC
from PIL import Image

from echodrop.core.config import EchoDropConfig
from echodrop.core.models import JobStage, TaggerBackend
from echodrop.core.pipeline import EchoDropPipeline
from echodrop.core.taggers.musicbrainz import MusicBrainzTagger
from echodrop.core.taggers.picard import PicardCliTagger


def _make_flac(path: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=0.25", "-c:a", "flac", str(path)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _make_jpeg_bytes(size: int = 800) -> bytes:
    img = Image.new("RGB", (size, size), (15, 180, 120))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_picard_cli_command_builder(tmp_path: Path) -> None:
    cfg = EchoDropConfig(picard_binary="picard")
    tagger = PicardCliTagger(cfg)
    cmd = tagger.build_command(tmp_path)
    assert "-e" in cmd
    assert f"LOAD {tmp_path}" in cmd
    assert "CLUSTER" in cmd
    assert "LOOKUP clustered" in cmd
    assert "SAVE_MATCHED" in cmd
    assert "QUIT force" in cmd


def test_full_pipeline_musicbrainz_sanitize_and_export(tmp_path: Path) -> None:
    src_album = tmp_path / "incoming_album"
    src_album.mkdir()
    t1 = src_album / "01 Opening.flac"
    t2 = src_album / "02 Closing.flac"
    _make_flac(t1)
    _make_flac(t2)

    export_root = tmp_path / "echo_nano_export"
    cfg = EchoDropConfig(
        staging_dir=str(tmp_path / "staging"),
        export_dir=str(export_root),
        tagger_backend=TaggerBackend.MUSICBRAINZ_BUILTIN.value,
        echo_sanitize_enabled=True,
        echo_cover_size=500,
    )
    pipeline = EchoDropPipeline(cfg)

    # Mock MusicBrainz API + Cover Art Archive on pipeline.mb_tagger
    fake_release = {
        "id": "rel-uuid-1",
        "title": "Echoes of Linux",
        "date": "2026-04-01",
        "artist-credit": [{"name": "Open Sound"}],
        "genres": [{"name": "ambient", "count": 5}],
        "media": [
            {
                "tracks": [
                    {"position": 1, "title": "Opening", "recording": {"id": "rec-1", "title": "Opening"}},
                    {"position": 2, "title": "Closing", "recording": {"id": "rec-2", "title": "Closing"}},
                ]
            }
        ],
    }
    pipeline.mb_tagger.search_release = MagicMock(return_value=fake_release)
    pipeline.mb_tagger.fetch_cover_art = MagicMock(return_value=_make_jpeg_bytes(900))

    events = []
    final = pipeline.process_local_path(
        src_album,
        query_hint="Open Sound - Echoes of Linux",
        destination_root=export_root,
        event_cb=events.append,
    )

    assert final.stage == JobStage.COMPLETED
    assert final.export_result is not None
    assert len(final.export_result.exported_files) == 2

    out1 = export_root / "Open Sound" / "Echoes of Linux" / "01 Opening.flac"
    out2 = export_root / "Open Sound" / "Echoes of Linux" / "02 Closing.flac"
    assert out1.exists() and out2.exists()

    flac1 = FLAC(out1)
    assert flac1["artist"] == ["Open Sound"]
    assert flac1["album"] == ["Echoes of Linux"]
    assert flac1["title"] == ["Opening"]
    assert flac1["tracknumber"] == ["1"]
    assert flac1["date"] == ["2026"]
    assert flac1["genre"] == ["Ambient"]
    assert len(flac1.pictures) == 1
    with Image.open(io.BytesIO(flac1.pictures[0].data)) as img:
        assert img.format == "JPEG"
        assert img.width <= 500 and img.height <= 500
        assert not img.info.get("progressive", False)


def test_musicbrainz_short_album_name_does_not_mismatch_artist_titled_release() -> None:
    cfg = EchoDropConfig()
    tagger = MusicBrainzTagger(cfg)

    wrong_release = {
        "id": "wrong-id",
        "title": "Kanye West",
        "status": "Official",
        "score": 100,
        "track-count": 4,
        "artist-credit": [{"name": "Swiss"}],
        "media": [{"tracks": [{"position": 1, "title": "Unrelated"}]}],
    }
    right_release = {
        "id": "right-id",
        "title": "ye",
        "status": "Official",
        "score": 100,
        "track-count": 7,
        "date": "2018-06-01",
        "artist-credit": [{"name": "Kanye West"}],
        "media": [
            {
                "tracks": [
                    {"position": 1, "title": "I Thought About Killing You"},
                    {"position": 2, "title": "Yikes"},
                    {"position": 3, "title": "All Mine"},
                    {"position": 4, "title": "Wouldn't Leave"},
                    {"position": 5, "title": "No Mistakes"},
                    {"position": 6, "title": "Ghost Town"},
                    {"position": 7, "title": "Violent Crimes"},
                ]
            }
        ],
    }

    local_tracks = ["I Thought About Killing You", "Yikes", "All Mine", "Wouldn't Leave", "No Mistakes", "Ghost Town", "Violent Crimes"]

    # Wrong release must score far lower and fail verification
    s_wrong = tagger._score_release_candidate(wrong_release, track_count=7, artist_hint="Kanye West", album_hint="ye")
    s_right = tagger._score_release_candidate(right_release, track_count=7, artist_hint="Kanye West", album_hint="ye")
    assert s_right > s_wrong + 80
    assert tagger._verify_release_match(wrong_release, "Kanye West", "ye", local_tracks) is False
    assert tagger._verify_release_match(right_release, "Kanye West", "ye", local_tracks) is True

    # Simulate _mb_get returning both candidates and ensure structured Lucene query picks 'ye'
    def fake_mb_get(endpoint: str, params: dict):
        if endpoint == "release":
            assert 'release:"ye"' in params["query"]
            assert 'artist:"Kanye West"' in params["query"]
            return {"releases": [wrong_release, right_release]}
        if endpoint == "release/right-id":
            return right_release
        return wrong_release

    tagger._mb_get = MagicMock(side_effect=fake_mb_get)
    matched = tagger.search_release(
        "Kanye West ye",
        track_count=7,
        artist_hint="Kanye West",
        album_hint="ye",
        track_titles=local_tracks,
    )
    assert matched is not None
    assert matched["title"] == "ye"
    assert tagger._extract_artist_credit(matched) == "Kanye West"
