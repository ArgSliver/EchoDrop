"""Tests for EchoDropConfig and core models."""

from pathlib import Path

from echodrop.core.config import EchoDropConfig
from echodrop.core.models import SearchCandidate, SourceBackend


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = EchoDropConfig(
        ui_toolkit="qt6",
        source_backend=SourceBackend.SLSKD_NICOTINE.value,
        slskd_url="http://127.0.0.1:5030",
        slskd_api_key="secret123",
        echo_cover_size=600,
        generate_m3u_playlist=True,
    )
    cfg.add_recent_query("Test Artist - Test Album")
    cfg.save(cfg_path)

    loaded = EchoDropConfig.load(cfg_path)
    assert loaded.ui_toolkit == "qt6"
    assert loaded.source_backend == "slskd_nicotine"
    assert loaded.slskd_api_key == "secret123"
    assert loaded.echo_cover_size == 600
    assert loaded.generate_m3u_playlist is True
    assert loaded.recent_queries == ["Test Artist - Test Album"]


def test_search_candidate_summary_label() -> None:
    cand = SearchCandidate(
        id="1",
        source=SourceBackend.SLSKD,
        title="Sample Album",
        format="flac",
        bitrate_kbps=980,
        file_count=10,
        total_size_bytes=300 * 1024 * 1024,
        peer_username="musicfan",
        has_free_slot=True,
    )
    lbl = cand.summary_label
    assert "FLAC" in lbl
    assert "10 tracks" in lbl
    assert "@musicfan (free slot)" in lbl
