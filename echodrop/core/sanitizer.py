"""Snowsky Echo Nano metadata, cover-art, and file sanitizer.

Fixes every known Snowsky Echo / Echo Nano firmware library quirk:
1. Strips prepended ID3v2 (and trailing ID3v1) headers from FLAC files — FiiO support
   confirmed stray ID3 tags on FLAC files break album art and library detection.
2. Strips extraneous metadata bloat (MUSICBRAINZ_*, COMMENT, COMPOSER, DISCNUMBER,
   TXXX, REPLAYGAIN_*, etc.) while preserving clean core tags:
   Title, Artist, Album, Track Number, Year, Genre (+ optional Album Artist).
3. Normalizes fractional track numbers ('01/12' -> '1') so the Echo Nano sorts album
   tracks in proper numerical order instead of mis-parsing fractions.
4. Converts embedded album art to baseline (non-progressive) JPEG resized to 500x500
   (configurable 300-650px), eliminating PNG/oversized-cover crashes and blank covers.
5. Writes ID3v2.3 for MP3 files (broadest embedded DAP compatibility).
6. Removes non-audio junk files (.cue, .log, .nfo, .sfv, .txt, .m3u, desktop.ini).
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK, TYER
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import CancelFlag, ProgressCallback
from echodrop.core.models import SanitizeReport

JUNK_EXTENSIONS = {".cue", ".log", ".nfo", ".sfv", ".txt", ".m3u", ".m3u8", ".md5", ".accurip", ".url", ".ini", ".db"}
JUNK_FILENAMES = {".ds_store", "thumbs.db", "desktop.ini"}
COVER_FILENAMES = ("cover", "folder", "front", "album", "artwork")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

CORE_VORBIS_TAGS = {"title", "artist", "album", "tracknumber", "date", "genre"}


def parse_plain_track_number(raw: str | int | None, fallback: int = 0) -> tuple[int, bool]:
    """Convert '01/12', '1/10', '03' -> (1, True/False indicating whether it was modified)."""
    if raw is None:
        return fallback, False
    text = str(raw).strip()
    if not text:
        return fallback, False
    had_fraction_or_pad = ("/" in text) or (len(text) > 1 and text.startswith("0"))
    match = re.search(r"(\d+)", text)
    if not match:
        return fallback, False
    num = int(match.group(1))
    changed = had_fraction_or_pad or (str(num) != text)
    return num, changed


def strip_id3_from_flac_bytes(flac_path: Path) -> bool:
    """Detect and safely strip prepended ID3v2 header (and trailing ID3v1) from a FLAC file."""
    data = flac_path.read_bytes()
    modified = False

    # Check for prepended ID3v2 header: 'ID3' + 2 version bytes + 1 flags byte + 4 syncsafe size bytes
    if len(data) >= 14 and data[:3] == b"ID3":
        flags = data[5]
        size_bytes = data[6:10]
        if all(b < 0x80 for b in size_bytes):
            tag_size = (
                (size_bytes[0] << 21)
                | (size_bytes[1] << 14)
                | (size_bytes[2] << 7)
                | size_bytes[3]
            )
            header_total = 10 + tag_size + (10 if (flags & 0x10) else 0)
            if header_total < len(data) and data[header_total : header_total + 4] == b"fLaC":
                data = data[header_total:]
                modified = True
            else:
                # Fallback: locate 'fLaC' magic header near start
                idx = data.find(b"fLaC", 0, min(len(data), 2 * 1024 * 1024))
                if idx > 0:
                    data = data[idx:]
                    modified = True

    # Check for trailing ID3v1 tag (last 128 bytes starting with 'TAG')
    if len(data) > 128 and data[-128:-125] == b"TAG" and data[:4] == b"fLaC":
        # Verify remaining FLAC data still parses cleanly before stripping
        candidate = data[:-128]
        tmp_check = flac_path.with_suffix(".flac.check")
        try:
            tmp_check.write_bytes(candidate)
            FLAC(tmp_check)
            data = candidate
            modified = True
        except Exception:
            pass
        finally:
            if tmp_check.exists():
                tmp_check.unlink()

    if modified:
        tmp_path = flac_path.with_suffix(".flac.clean")
        tmp_path.write_bytes(data)
        tmp_path.replace(flac_path)
    return modified


def convert_to_echo_jpeg(image_bytes: bytes, max_size: int = 500, quality: int = 88) -> tuple[bytes, int, int]:
    """Convert any image bytes (PNG/WebP/huge/progressive JPEG) to baseline RGB JPEG <= max_size."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        max_dim = max(128, min(1000, int(max_size)))
        if img.width > max_dim or img.height > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        # CRITICAL: progressive=False produces baseline JPEG required by Snowsky Echo firmware
        img.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
        return buf.getvalue(), img.width, img.height


def find_folder_cover(folder: Path) -> bytes | None:
    """Find a local cover image inside the album directory as fallback."""
    if not folder.is_dir():
        return None
    candidates: list[Path] = []
    for entry in folder.iterdir():
        if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
            candidates.append(entry)
    if not candidates:
        return None
    for preferred in COVER_FILENAMES:
        for path in candidates:
            if preferred in path.stem.lower():
                return path.read_bytes()
    return candidates[0].read_bytes()


class EchoNanoSanitizer:
    """Sanitizes audio files and album directories for Snowsky Echo Nano."""

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config

    def sanitize_directory(
        self,
        directory: Path,
        fallback_cover: bytes | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> SanitizeReport:
        report = SanitizeReport()
        if not directory.exists():
            return report

        if fallback_cover is None:
            fallback_cover = find_folder_cover(directory)

        audio_files = sorted(
            p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
        )

        # Clean junk files first
        if self.config.echo_remove_junk_files:
            for entry in list(directory.rglob("*")):
                if not entry.is_file():
                    continue
                if entry.suffix.lower() in JUNK_EXTENSIONS or entry.name.lower() in JUNK_FILENAMES:
                    try:
                        entry.unlink()
                        report.junk_files_removed += 1
                    except OSError:
                        pass

        total = max(1, len(audio_files))
        for idx, audio_path in enumerate(audio_files, start=1):
            if cancel_flag:
                cancel_flag.check()
            self.sanitize_file(audio_path, report=report, fallback_cover=fallback_cover, fallback_track_num=idx)
            if progress_cb:
                progress_cb(idx / total, f"Echo Nano sanitized {idx}/{len(audio_files)}: {audio_path.name}")

        return report

    def sanitize_file(
        self,
        path: Path,
        report: SanitizeReport | None = None,
        fallback_cover: bytes | None = None,
        fallback_track_num: int = 1,
    ) -> SanitizeReport:
        report = report or SanitizeReport()
        ext = path.suffix.lower()

        try:
            if ext == ".flac":
                self._sanitize_flac(path, report, fallback_cover, fallback_track_num)
            elif ext == ".mp3":
                self._sanitize_mp3(path, report, fallback_cover, fallback_track_num)
            elif ext in {".m4a", ".mp4", ".alac"}:
                self._sanitize_mp4(path, report, fallback_cover, fallback_track_num)
            else:
                self._sanitize_generic(path, report, fallback_track_num)
            report.files_processed += 1
        except Exception as exc:
            report.warnings.append(f"{path.name}: {exc}")

        return report

    def _sanitize_flac(
        self,
        path: Path,
        report: SanitizeReport,
        fallback_cover: bytes | None,
        fallback_track_num: int,
    ) -> None:
        if self.config.echo_strip_id3_from_flac:
            if strip_id3_from_flac_bytes(path):
                report.id3_on_flac_stripped += 1

        audio = FLAC(path)
        allowed = set(CORE_VORBIS_TAGS)
        if self.config.echo_keep_album_artist:
            allowed.add("albumartist")

        # Extract core values
        title = (audio.get("title") or [path.stem])[0]
        artist = (audio.get("artist") or ["Unknown Artist"])[0]
        album = (audio.get("album") or [path.parent.name or "Unknown Album"])[0]
        raw_track = (audio.get("tracknumber") or [""])[0]
        year = (audio.get("date") or audio.get("year") or [""])[0]
        genre = (audio.get("genre") or [""])[0]
        album_artist = (audio.get("albumartist") or [""])[0]

        if self.config.echo_strip_extra_tags:
            existing_keys = list(audio.keys())
            removed = [k for k in existing_keys if k.lower() not in allowed]
            report.extra_tags_removed += len(removed)
            audio.delete()

        audio["title"] = [str(title).strip()]
        audio["artist"] = [str(artist).strip()]
        audio["album"] = [str(album).strip()]

        if self.config.echo_plain_track_numbers:
            track_int, changed = parse_plain_track_number(raw_track, fallback=fallback_track_num)
            if changed:
                report.track_numbers_fixed += 1
            audio["tracknumber"] = [str(track_int)]
        elif raw_track:
            audio["tracknumber"] = [str(raw_track)]

        clean_year = str(year).strip()[:4]
        if clean_year:
            audio["date"] = [clean_year]
        if str(genre).strip():
            audio["genre"] = [str(genre).strip()]
        if self.config.echo_keep_album_artist and str(album_artist).strip():
            audio["albumartist"] = [str(album_artist).strip()]

        # Sanitize cover art -> single baseline JPEG <= echo_cover_size
        cover_src = audio.pictures[0].data if audio.pictures else fallback_cover
        if cover_src:
            jpeg_bytes, width, height = convert_to_echo_jpeg(
                cover_src,
                max_size=self.config.echo_cover_size,
                quality=self.config.echo_jpeg_quality,
            )
            pic = Picture()
            pic.type = 3  # Front Cover
            pic.mime = "image/jpeg"
            pic.desc = "Cover"
            pic.width = width
            pic.height = height
            pic.depth = 24
            pic.data = jpeg_bytes
            audio.clear_pictures()
            audio.add_picture(pic)
            report.covers_converted += 1

        audio.save()

    def _sanitize_mp3(
        self,
        path: Path,
        report: SanitizeReport,
        fallback_cover: bytes | None,
        fallback_track_num: int,
    ) -> None:
        try:
            old_tags = ID3(path)
        except Exception:
            old_tags = ID3()

        def first_text(frame_id: str, default: str = "") -> str:
            frame = old_tags.get(frame_id)
            if frame and getattr(frame, "text", None):
                return str(frame.text[0]).strip()
            return default

        title = first_text("TIT2", path.stem)
        artist = first_text("TPE1", "Unknown Artist")
        album = first_text("TALB", path.parent.name or "Unknown Album")
        raw_track = first_text("TRCK", "")
        year = (first_text("TYER") or first_text("TDRC"))[:4]
        genre = first_text("TCON", "")
        album_artist = first_text("TPE2", "")

        apics = old_tags.getall("APIC")
        cover_src = apics[0].data if apics else fallback_cover

        core_ids = {"TIT2", "TPE1", "TALB", "TRCK", "TYER", "TDRC", "TCON", "APIC"}
        if self.config.echo_keep_album_artist:
            core_ids.add("TPE2")

        if self.config.echo_strip_extra_tags:
            removed = sum(1 for k in old_tags.keys() if k.split(":")[0] not in core_ids)
            report.extra_tags_removed += removed
            new_tags = ID3()
        else:
            new_tags = old_tags

        new_tags["TIT2"] = TIT2(encoding=3, text=title)
        new_tags["TPE1"] = TPE1(encoding=3, text=artist)
        new_tags["TALB"] = TALB(encoding=3, text=album)

        if self.config.echo_plain_track_numbers:
            track_int, changed = parse_plain_track_number(raw_track, fallback=fallback_track_num)
            if changed:
                report.track_numbers_fixed += 1
            new_tags["TRCK"] = TRCK(encoding=3, text=str(track_int))
        elif raw_track:
            new_tags["TRCK"] = TRCK(encoding=3, text=raw_track)

        if year:
            new_tags["TYER"] = TYER(encoding=3, text=year)
            new_tags["TDRC"] = TDRC(encoding=3, text=year)
        if genre:
            new_tags["TCON"] = TCON(encoding=3, text=genre)
        if self.config.echo_keep_album_artist and album_artist:
            new_tags["TPE2"] = TPE2(encoding=3, text=album_artist)

        if cover_src:
            jpeg_bytes, _, _ = convert_to_echo_jpeg(
                cover_src,
                max_size=self.config.echo_cover_size,
                quality=self.config.echo_jpeg_quality,
            )
            new_tags.delall("APIC")
            new_tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=jpeg_bytes))
            report.covers_converted += 1

        # Save strictly as ID3v2.3 (most compatible with Snowsky Echo / embedded DAPs)
        new_tags.save(path, v2_version=3, v1=0)

    def _sanitize_mp4(
        self,
        path: Path,
        report: SanitizeReport,
        fallback_cover: bytes | None,
        fallback_track_num: int,
    ) -> None:
        audio = MP4(path)
        title = (audio.get("\xa9nam") or [path.stem])[0]
        artist = (audio.get("\xa9ART") or ["Unknown Artist"])[0]
        album = (audio.get("\xa9alb") or [path.parent.name or "Unknown Album"])[0]
        trkn = audio.get("trkn")
        raw_track = trkn[0][0] if trkn and trkn[0] else fallback_track_num
        had_total = bool(trkn and trkn[0] and len(trkn[0]) > 1 and trkn[0][1])
        year = str((audio.get("\xa9day") or [""])[0])[:4]
        genre = str((audio.get("\xa9gen") or [""])[0])
        album_artist = str((audio.get("aART") or [""])[0])
        covr = audio.get("covr")
        cover_src = bytes(covr[0]) if covr else fallback_cover

        allowed = {"\xa9nam", "\xa9ART", "\xa9alb", "trkn", "\xa9day", "\xa9gen", "covr"}
        if self.config.echo_keep_album_artist:
            allowed.add("aART")

        if self.config.echo_strip_extra_tags:
            removed = sum(1 for k in list(audio.keys()) if k not in allowed)
            report.extra_tags_removed += removed
            audio.delete()

        audio["\xa9nam"] = [str(title).strip()]
        audio["\xa9ART"] = [str(artist).strip()]
        audio["\xa9alb"] = [str(album).strip()]
        track_int, changed = parse_plain_track_number(raw_track, fallback=fallback_track_num)
        if changed or had_total:
            report.track_numbers_fixed += 1
        audio["trkn"] = [(track_int, 0)]
        if year:
            audio["\xa9day"] = [year]
        if genre:
            audio["\xa9gen"] = [genre]
        if self.config.echo_keep_album_artist and album_artist:
            audio["aART"] = [album_artist]

        if cover_src:
            jpeg_bytes, _, _ = convert_to_echo_jpeg(
                cover_src,
                max_size=self.config.echo_cover_size,
                quality=self.config.echo_jpeg_quality,
            )
            audio["covr"] = [MP4Cover(jpeg_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
            report.covers_converted += 1

        audio.save()

    def _sanitize_generic(self, path: Path, report: SanitizeReport, fallback_track_num: int) -> None:
        mf = mutagen.File(path, easy=True)
        if mf is None or mf.tags is None:
            return
        raw_track = (mf.tags.get("tracknumber") or [""])[0]
        if self.config.echo_plain_track_numbers:
            track_int, changed = parse_plain_track_number(raw_track, fallback=fallback_track_num)
            if changed:
                report.track_numbers_fixed += 1
            mf.tags["tracknumber"] = [str(track_int)]
            mf.save()
