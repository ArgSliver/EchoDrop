"""Real audio binary tests for Snowsky Echo Nano sanitizer and sequential exporter."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TRCK, TXXX
from PIL import Image

from echodrop.core.config import EchoDropConfig
from echodrop.core.exporter import EchoNanoExporter, sanitize_fat_component
from echodrop.core.sanitizer import EchoNanoSanitizer, parse_plain_track_number


def _make_sample_flac(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.3",
            "-c:a",
            "flac",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _make_sample_mp3(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.3",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _make_png_bytes(width: int = 1200, height: int = 1200) -> bytes:
    img = Image.new("RGBA", (width, height), (40, 120, 220, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _prepend_fake_id3v2(flac_path: Path) -> None:
    """Prepend a syntactically valid 30-byte ID3v2.3 header in front of a real FLAC file."""
    body = b"\x00" * 20
    size = len(body)
    syncsafe = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    header = b"ID3\x03\x00\x00" + syncsafe + body
    flac_path.write_bytes(header + flac_path.read_bytes())


def test_parse_plain_track_number() -> None:
    assert parse_plain_track_number("01/12") == (1, True)
    assert parse_plain_track_number("3/10") == (3, True)
    assert parse_plain_track_number("7") == (7, False)
    assert parse_plain_track_number("", fallback=4) == (4, False)


def test_flac_echo_nano_sanitizer_fixes_all_quirks(tmp_path: Path) -> None:
    album_dir = tmp_path / "dirty_album"
    album_dir.mkdir()
    flac_path = album_dir / "track.flac"
    _make_sample_flac(flac_path)

    # Populate messy tags + oversized RGBA PNG cover + junk files
    audio = FLAC(flac_path)
    audio["title"] = ["Midnight Signal"]
    audio["artist"] = ["Synth Runner"]
    audio["album"] = ["Neon Horizon"]
    audio["tracknumber"] = ["02/10"]
    audio["date"] = ["2025-05-14"]
    audio["genre"] = ["Electronic"]
    audio["musicbrainz_trackid"] = ["1234-5678"]
    audio["comment"] = ["Ripped with random tool"]
    audio["composer"] = ["Someone"]

    pic = Picture()
    pic.type = 3
    pic.mime = "image/png"
    pic.data = _make_png_bytes(1200, 1200)
    audio.add_picture(pic)
    audio.save()

    # Prepend broken ID3v2 header onto the FLAC (classic Echo Nano bug)
    _prepend_fake_id3v2(flac_path)
    assert flac_path.read_bytes()[:3] == b"ID3"

    # Drop junk files that clutter Echo Nano scans
    (album_dir / "album.cue").write_text("FILE test", encoding="utf-8")
    (album_dir / "rip.log").write_text("LOG", encoding="utf-8")

    cfg = EchoDropConfig(echo_cover_size=500, echo_keep_album_artist=False)
    sanitizer = EchoNanoSanitizer(cfg)
    report = sanitizer.sanitize_directory(album_dir)

    assert report.files_processed == 1
    assert report.id3_on_flac_stripped == 1
    assert report.track_numbers_fixed == 1
    assert report.covers_converted == 1
    assert report.junk_files_removed == 2
    assert report.extra_tags_removed >= 3
    assert not (album_dir / "album.cue").exists()
    assert not (album_dir / "rip.log").exists()

    # Verify clean FLAC magic bytes
    assert flac_path.read_bytes()[:4] == b"fLaC"

    cleaned = FLAC(flac_path)
    assert cleaned["title"] == ["Midnight Signal"]
    assert cleaned["artist"] == ["Synth Runner"]
    assert cleaned["album"] == ["Neon Horizon"]
    assert cleaned["tracknumber"] == ["2"]
    assert cleaned["date"] == ["2025"]
    assert cleaned["genre"] == ["Electronic"]
    assert "musicbrainz_trackid" not in cleaned
    assert "comment" not in cleaned
    assert "composer" not in cleaned

    # Verify cover art is baseline non-progressive RGB JPEG <= 500x500
    assert len(cleaned.pictures) == 1
    out_pic = cleaned.pictures[0]
    assert out_pic.mime == "image/jpeg"
    with Image.open(io.BytesIO(out_pic.data)) as img:
        assert img.format == "JPEG"
        assert img.mode == "RGB"
        assert img.width <= 500 and img.height <= 500
        assert not img.info.get("progressive", False)


def test_mp3_echo_nano_sanitizer_id3v23_and_art(tmp_path: Path) -> None:
    mp3_path = tmp_path / "song.mp3"
    _make_sample_mp3(mp3_path)

    tags = ID3()
    tags["TIT2"] = TIT2(encoding=3, text="Solar Drift")
    tags["TPE1"] = TPE1(encoding=3, text="Echo Wave")
    tags["TALB"] = TALB(encoding=3, text="Cassette Dreams")
    tags["TRCK"] = TRCK(encoding=3, text="01/08")
    tags.add(TXXX(encoding=3, desc="MUSICBRAINZ_ALBUMID", text="deadbeef"))
    tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Front", data=_make_png_bytes(900, 900)))
    tags.save(mp3_path, v2_version=4)

    cfg = EchoDropConfig(echo_cover_size=400)
    report = EchoNanoSanitizer(cfg).sanitize_file(mp3_path)
    assert report.files_processed == 1
    assert report.track_numbers_fixed == 1
    assert report.covers_converted == 1

    out = ID3(mp3_path)
    assert out.version == (2, 3, 0)
    assert str(out["TRCK"]) == "1"
    assert not out.getall("TXXX")
    apics = out.getall("APIC")
    assert len(apics) == 1
    assert apics[0].mime == "image/jpeg"
    with Image.open(io.BytesIO(apics[0].data)) as img:
        assert img.format == "JPEG"
        assert img.width <= 400 and img.height <= 400


def test_sequential_exporter_fat_safe_and_m3u(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()

    # Create tracks out of order with FAT-illegal characters in artist/album
    specs = [(3, "Third?"), (1, "First: Track"), (2, "Second*")]
    files: list[Path] = []
    for num, title in specs:
        p = src_dir / f"raw_{num}.flac"
        _make_sample_flac(p)
        audio = FLAC(p)
        audio["title"] = [title]
        audio["artist"] = ["Artist: /?"]
        audio["album"] = ["Album* <Live>"]
        audio["tracknumber"] = [str(num)]
        audio.save()
        files.append(p)

    dest = tmp_path / "echo_sd"
    cfg = EchoDropConfig(export_dir=str(dest), sequential_copy=True, generate_m3u_playlist=True)
    result = EchoNanoExporter(cfg).export_files(files, destination_root=dest)

    assert len(result.exported_files) == 3
    names = [p.name for p in result.exported_files]
    assert names[0].startswith("01 ")
    assert names[1].startswith("02 ")
    assert names[2].startswith("03 ")

    # Check strictly increasing mtime for FAT ordering
    mtimes = [p.stat().st_mtime for p in result.exported_files]
    assert mtimes[0] < mtimes[1] < mtimes[2]

    # Check Echo Nano slash-prefixed .m3u playlist
    assert result.playlist_path is not None and result.playlist_path.exists()
    lines = result.playlist_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#EXTM3U"
    assert all(line.startswith("/") for line in lines[1:])
    assert sanitize_fat_component('A:B/C*?"<>|') == "A_B_C______"
