"""Native MusicBrainz REST API v2 + Cover Art Archive tagger."""

from __future__ import annotations

import difflib
import re
import time
from pathlib import Path
from typing import Any

import mutagen
import requests
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK
from mutagen.mp4 import MP4, MP4Cover

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import CancelFlag, ProgressCallback
from echodrop.core.models import TrackMetadata

MB_BASE_URL = "https://musicbrainz.org/ws/2"
CAA_BASE_URL = "https://coverartarchive.org"

from collections import Counter

TRACK_NUM_PREFIX_RE = re.compile(r"^\s*(\d{1,3})\s*[-._)\s]+\s*(.+)$")
ALBUM_PREFIX_RE = re.compile(r"^(?:Album|EP|Single)\s*[-–—:]\s*", re.IGNORECASE)
LUCENE_SPECIAL_RE = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
STAGING_DIR_RE = re.compile(r"^(?:job|local)-[0-9a-f]{6,}$", re.IGNORECASE)
PAREN_NOISE_RE = re.compile(
    r"\s*[\[(]\s*(?:official\s+(?:music\s+)?video|official\s+audio|lyrics?|hd|4k|hq|audio|visualizer|remaster(?:ed)?(?:\s+\d{4})?)\s*[\])]",
    re.IGNORECASE,
)


def _escape_lucene(text: str) -> str:
    return LUCENE_SPECIAL_RE.sub(r"\\\1", (text or "").strip())


def clean_album_guess(raw: str) -> str:
    """Strip YouTube Music prefixes like 'Album - ye' -> 'ye'."""
    text = ALBUM_PREFIX_RE.sub("", (raw or "").strip()).strip()
    return text or (raw or "").strip()


def _parse_artist_album_hint(hint: str) -> tuple[str, str]:
    """Parse 'Artist - Album' style strings while stripping YT Music prefixes."""
    cleaned = clean_album_guess(hint)
    for sep in (" - ", " – ", " — "):
        if sep in cleaned:
            left, right = cleaned.split(sep, 1)
            return left.strip(), clean_album_guess(right)
    return "", cleaned


def _norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _text_sim(a: str, b: str) -> float:
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _primary_artist(raw_artist: str) -> str:
    """Extract primary artist when yt-dlp joins featured artists with commas or feat."""
    text = (raw_artist or "").strip()
    lower = text.lower()
    for sep in (",", ";", " feat.", " ft.", " featuring "):
        idx = lower.find(sep)
        if idx > 1:
            return text[:idx].strip()
    return text


def clean_title_guess(raw: str) -> str:
    """Clean YouTube/Soulseek noise out of filenames or track titles."""
    text = raw.strip()
    match = TRACK_NUM_PREFIX_RE.match(text)
    if match:
        text = match.group(2).strip()
    text = PAREN_NOISE_RE.sub("", text).strip()
    return text or raw.strip()


def extract_basic_tags(audio_path: Path) -> dict[str, str]:
    """Read basic existing tags or infer artist/title/track from filename."""
    info = {"title": "", "artist": "", "album": "", "track": "", "year": "", "genre": ""}
    try:
        mf = mutagen.File(audio_path, easy=True)
        if mf and mf.tags:
            for key, out_key in [
                ("title", "title"),
                ("artist", "artist"),
                ("album", "album"),
                ("tracknumber", "track"),
                ("date", "year"),
                ("genre", "genre"),
            ]:
                vals = mf.tags.get(key)
                if vals:
                    info[out_key] = str(vals[0]).strip()
    except Exception:
        pass

    if info["album"]:
        info["album"] = clean_album_guess(info["album"])

    stem = audio_path.stem
    if not info["track"]:
        m = TRACK_NUM_PREFIX_RE.match(stem)
        if m:
            info["track"] = str(int(m.group(1)))

    if not info["title"]:
        cleaned = clean_title_guess(stem)
        if " - " in cleaned and not info["artist"]:
            parts = cleaned.split(" - ", 1)
            info["artist"] = parts[0].strip()
            info["title"] = parts[1].strip()
        else:
            info["title"] = cleaned

    if not info["album"] and audio_path.parent.name and not STAGING_DIR_RE.match(audio_path.parent.name):
        info["album"] = clean_album_guess(audio_path.parent.name)
    return info


class MusicBrainzTagger:
    """Queries MusicBrainz WS/2 and Cover Art Archive, then writes clean tags via mutagen."""

    def __init__(self, config: EchoDropConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()
        self._last_request_ts = 0.0

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.config.musicbrainz_user_agent,
            "Accept": "application/json",
        }

    def _rate_limit(self) -> None:
        """Respect MusicBrainz 1 request/sec rate limit."""
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < 1.25:
            time.sleep(1.25 - elapsed)
        self._last_request_ts = time.monotonic()

    def _mb_get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        params = dict(params)
        params["fmt"] = "json"
        url = f"{MB_BASE_URL}/{endpoint.lstrip('/')}"
        last_exc: Exception | None = None
        for attempt in range(3):
            self._rate_limit()
            try:
                resp = self.session.get(url, params=params, headers=self._headers(), timeout=15)
                if resp.status_code in (429, 503) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                return resp.json()
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def fetch_cover_art(self, release_mbid: str) -> bytes | None:
        """Download front cover art from Cover Art Archive (prefers 500px thumbnail)."""
        if not release_mbid or not self.config.fetch_cover_art:
            return None
        for suffix in ("front-500", "front"):
            try:
                resp = self.session.get(
                    f"{CAA_BASE_URL}/release/{release_mbid}/{suffix}",
                    headers={"User-Agent": self.config.musicbrainz_user_agent},
                    timeout=15,
                    allow_redirects=True,
                )
                if resp.status_code == 200 and resp.content:
                    return resp.content
            except requests.RequestException:
                continue
        return None

    def _score_release_candidate(
        self,
        rel: dict[str, Any],
        track_count: int = 0,
        artist_hint: str = "",
        album_hint: str = "",
    ) -> float:
        score = float(rel.get("score") or 0)
        if rel.get("status") == "Official":
            score += 12.0
        elif rel.get("status") == "Bootleg":
            score -= 15.0

        rel_tracks = int(rel.get("track-count") or 0)
        if track_count > 1 and rel_tracks == track_count:
            score += 25.0
        elif track_count > 1 and rel_tracks > 0:
            score -= min(30.0, abs(rel_tracks - track_count) * 3.0)

        rel_title = str(rel.get("title") or "")
        rel_artist = self._extract_artist_credit(rel)

        if artist_hint:
            a_sim = _text_sim(artist_hint, rel_artist)
            if a_sim >= 0.8:
                score += 45.0
            elif a_sim >= 0.5:
                score += 15.0
            else:
                score -= 65.0

        if album_hint:
            t_sim = _text_sim(album_hint, rel_title)
            if t_sim >= 0.85:
                score += 45.0
            elif t_sim >= 0.55:
                score += 15.0
            else:
                score -= 40.0
            # Penalize false matches where the candidate's album title is actually our artist name
            if artist_hint and _text_sim(artist_hint, rel_title) >= 0.85 and _text_sim(artist_hint, album_hint) < 0.7:
                score -= 55.0

        if rel.get("date"):
            score += 3.0
        return score

    def _verify_release_match(
        self,
        release: dict[str, Any],
        artist_hint: str,
        album_hint: str,
        track_titles: list[str],
    ) -> bool:
        """Guard against overwriting an album with an unrelated MusicBrainz release."""
        rel_artist = self._extract_artist_credit(release)
        rel_album = str(release.get("title") or "")

        a_sim = _text_sim(artist_hint, rel_artist) if artist_hint else 0.6
        t_sim = _text_sim(album_hint, rel_album) if album_hint else 0.6

        # If we know the artist and MusicBrainz returned a completely different artist, reject
        if artist_hint and a_sim < 0.45:
            return False

        # If we have full tracks from MusicBrainz and multiple local track titles, verify overlap
        mb_tracks: list[str] = []
        for medium in release.get("media") or []:
            for tr in medium.get("tracks") or []:
                title = str(tr.get("title") or (tr.get("recording") or {}).get("title") or "")
                if title:
                    mb_tracks.append(title)

        if mb_tracks and len(track_titles) > 1:
            matched = 0
            for local_title in track_titles:
                best_tr_sim = max((_text_sim(local_title, mt) for mt in mb_tracks), default=0.0)
                if best_tr_sim >= 0.55:
                    matched += 1
            overlap = matched / len(track_titles)
            if overlap >= 0.35:
                return True
            # Require strong artist + album match if filenames were generic (e.g. Track 01)
            return a_sim >= 0.75 and t_sim >= 0.75

        if album_hint and t_sim < 0.45 and a_sim < 0.75:
            return False
        return True

    def _lookup_release_via_recording(
        self,
        track_title: str,
        artist_hint: str,
        album_hint: str,
        track_count: int,
    ) -> dict[str, Any] | None:
        """Fallback: find the album release by looking up track 1's recording + artist."""
        if not track_title:
            return None
        q_parts = [f'recording:"{_escape_lucene(track_title)}"']
        if artist_hint:
            q_parts.append(f'artist:"{_escape_lucene(artist_hint)}"')
        data = self._mb_get("recording", {"query": " AND ".join(q_parts), "limit": 5})
        best_rel: dict[str, Any] | None = None
        best_score = -999.0
        for rec in data.get("recordings") or []:
            rec_artist = self._extract_artist_credit(rec)
            for rel in rec.get("releases") or []:
                rel_copy = dict(rel)
                if not rel_copy.get("artist-credit") and rec.get("artist-credit"):
                    rel_copy["artist-credit"] = rec["artist-credit"]
                sc = self._score_release_candidate(
                    rel_copy,
                    track_count=track_count,
                    artist_hint=artist_hint or rec_artist,
                    album_hint=album_hint,
                )
                if sc > best_score:
                    best_score = sc
                    best_rel = rel_copy
        if not best_rel or not best_rel.get("id"):
            return None
        try:
            return self._mb_get(
                f"release/{best_rel['id']}",
                {"inc": "recordings artist-credits release-groups genres tags"},
            )
        except requests.RequestException:
            return best_rel

    def search_release(
        self,
        query: str,
        track_count: int = 0,
        artist_hint: str = "",
        album_hint: str = "",
        track_titles: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Search MusicBrainz for the best matching release using structured Lucene queries."""
        candidate_queries: list[str] = []
        if album_hint and artist_hint:
            candidate_queries.append(
                f'release:"{_escape_lucene(album_hint)}" AND artist:"{_escape_lucene(artist_hint)}"'
            )
        if album_hint and track_count > 1:
            candidate_queries.append(f'release:"{_escape_lucene(album_hint)}" AND tracks:{track_count}')
        if query.strip():
            candidate_queries.append(query.strip())

        seen_ids: set[str] = set()
        collected: list[dict[str, Any]] = []
        for q in candidate_queries:
            try:
                data = self._mb_get("release", {"query": q, "limit": 8})
            except requests.RequestException:
                continue
            for rel in data.get("releases") or []:
                rid = str(rel.get("id") or "")
                if rid and rid in seen_ids:
                    continue
                if rid:
                    seen_ids.add(rid)
                collected.append(rel)
            # Stop early if our structured artist+album query already produced a high-confidence match
            if collected:
                top_score = max(
                    self._score_release_candidate(r, track_count, artist_hint, album_hint) for r in collected
                )
                if top_score >= 150.0:
                    break

        best_full: dict[str, Any] | None = None
        if collected:
            ranked = sorted(
                collected,
                key=lambda r: self._score_release_candidate(r, track_count, artist_hint, album_hint),
                reverse=True,
            )
            for cand in ranked[:3]:
                release_id = cand.get("id")
                if not release_id:
                    continue
                try:
                    full = self._mb_get(
                        f"release/{release_id}",
                        {"inc": "recordings artist-credits release-groups genres tags"},
                    )
                except requests.RequestException:
                    full = cand
                if self._verify_release_match(full, artist_hint, album_hint, track_titles or []):
                    best_full = full
                    break

        if best_full is None and track_titles:
            try:
                fallback = self._lookup_release_via_recording(
                    track_titles[0], artist_hint=artist_hint, album_hint=album_hint, track_count=track_count
                )
                if fallback and self._verify_release_match(fallback, artist_hint, album_hint, track_titles):
                    best_full = fallback
            except requests.RequestException:
                pass

        return best_full

    def search_recording(self, query: str, artist_hint: str = "", title_hint: str = "") -> dict[str, Any] | None:
        """Search MusicBrainz for a single track recording."""
        q = query.strip()
        if title_hint and artist_hint:
            q = f'recording:"{_escape_lucene(title_hint)}" AND artist:"{_escape_lucene(artist_hint)}"'
        data = self._mb_get("recording", {"query": q, "limit": 5})
        recordings = data.get("recordings") or []
        if not recordings and q != query.strip() and query.strip():
            data = self._mb_get("recording", {"query": query.strip(), "limit": 5})
            recordings = data.get("recordings") or []
        if not recordings:
            return None
        if artist_hint:
            recordings.sort(
                key=lambda r: (
                    float(r.get("score") or 0) + (_text_sim(artist_hint, self._extract_artist_credit(r)) * 40.0)
                ),
                reverse=True,
            )
        return recordings[0]

    @staticmethod
    def _extract_artist_credit(obj: dict[str, Any]) -> str:
        credits = obj.get("artist-credit") or []
        parts: list[str] = []
        for entry in credits:
            if isinstance(entry, dict):
                name = entry.get("name") or (entry.get("artist") or {}).get("name") or ""
                joinphrase = entry.get("joinphrase") or ""
                parts.append(f"{name}{joinphrase}")
        return "".join(parts).strip()

    @staticmethod
    def _extract_genre(release: dict[str, Any]) -> str:
        for field in ("genres", "tags"):
            items = release.get(field) or []
            if not items and isinstance(release.get("release-group"), dict):
                items = release["release-group"].get(field) or []
            if items:
                best = max(items, key=lambda x: int(x.get("count") or 0))
                name = str(best.get("name") or "").strip()
                if name:
                    return name.title()
        return ""

    @staticmethod
    def _match_track_to_release(
        file_info: dict[str, str],
        release_tracks: list[dict[str, Any]],
        fallback_index: int,
    ) -> dict[str, Any] | None:
        if not release_tracks:
            return None
        title_guess = clean_title_guess(file_info.get("title") or "").lower()
        track_num_str = file_info.get("track") or ""
        try:
            track_num = int(str(track_num_str).split("/")[0])
        except ValueError:
            track_num = 0

        best_track: dict[str, Any] | None = None
        best_score = 0.0
        for idx, tr in enumerate(release_tracks, start=1):
            tr_title = str(tr.get("title") or (tr.get("recording") or {}).get("title") or "").lower()
            sim = difflib.SequenceMatcher(None, title_guess, tr_title).ratio() if title_guess and tr_title else 0.0
            pos = int(tr.get("position") or idx)
            if track_num and pos == track_num:
                sim += 0.35
            if sim > best_score:
                best_score = sim
                best_track = tr

        if best_score >= 0.45 and best_track is not None:
            return best_track
        if 0 <= fallback_index < len(release_tracks):
            return release_tracks[fallback_index]
        return None

    def tag_files(
        self,
        audio_files: list[Path],
        query_hint: str = "",
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> tuple[list[TrackMetadata], bytes | None]:
        """Tag a list of audio files using MusicBrainz metadata + Cover Art Archive."""
        if not audio_files:
            return [], None

        audio_files = [p for p in audio_files if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
        if not audio_files:
            return [], None

        if cancel_flag:
            cancel_flag.check()

        all_infos = [extract_basic_tags(p) for p in audio_files]
        artist_counts = Counter(_primary_artist(inf["artist"]) for inf in all_infos if inf.get("artist"))
        album_counts = Counter(clean_album_guess(inf["album"]) for inf in all_infos if inf.get("album"))
        track_titles = [clean_title_guess(inf.get("title") or p.stem) for inf, p in zip(all_infos, audio_files)]

        embedded_artist = artist_counts.most_common(1)[0][0] if artist_counts else ""
        embedded_album = album_counts.most_common(1)[0][0] if album_counts else ""

        hint_artist, hint_album = ("", "")
        raw_hint = query_hint.strip()
        if raw_hint and not raw_hint.startswith("http"):
            hint_artist, hint_album = _parse_artist_album_hint(raw_hint)

        artist_hint = embedded_artist or hint_artist
        album_hint = embedded_album or hint_album
        search_query = (
            " ".join(p for p in (artist_hint, album_hint) if p).strip()
            or (raw_hint if raw_hint and not raw_hint.startswith("http") else "")
            or track_titles[0]
        )

        if progress_cb:
            label = f"{artist_hint} - {album_hint}" if (artist_hint and album_hint) else search_query
            progress_cb(0.15, f"Looking up '{label}' on MusicBrainz...")

        release: dict[str, Any] | None = None
        recording: dict[str, Any] | None = None
        try:
            if len(audio_files) > 1:
                release = self.search_release(
                    search_query,
                    track_count=len(audio_files),
                    artist_hint=artist_hint,
                    album_hint=album_hint,
                    track_titles=track_titles,
                )
            else:
                recording = self.search_recording(
                    search_query,
                    artist_hint=artist_hint,
                    title_hint=track_titles[0] if track_titles else "",
                )
                if recording and recording.get("releases"):
                    rel_id = recording["releases"][0].get("id")
                    if rel_id:
                        try:
                            release = self._mb_get(
                                f"release/{rel_id}",
                                {"inc": "recordings artist-credits release-groups genres tags"},
                            )
                        except requests.RequestException:
                            release = recording["releases"][0]
                if not release:
                    release = self.search_release(
                        search_query,
                        track_count=1,
                        artist_hint=artist_hint,
                        album_hint=album_hint,
                        track_titles=track_titles,
                    )
        except requests.RequestException:
            release = None

        if cancel_flag:
            cancel_flag.check()

        release_tracks: list[dict[str, Any]] = []
        release_artist = ""
        release_album = ""
        release_year = ""
        release_genre = ""
        release_mbid = ""
        cover_bytes: bytes | None = None

        if release:
            release_mbid = str(release.get("id") or "")
            release_album = str(release.get("title") or "")
            release_artist = self._extract_artist_credit(release)
            raw_date = str(release.get("date") or "")
            release_year = raw_date[:4] if len(raw_date) >= 4 else raw_date
            release_genre = self._extract_genre(release)
            for medium in release.get("media") or []:
                for tr in medium.get("tracks") or []:
                    release_tracks.append(tr)
            if release_mbid and self.config.fetch_cover_art:
                if progress_cb:
                    progress_cb(0.45, f"Fetching cover art for '{release_album}'...")
                cover_bytes = self.fetch_cover_art(release_mbid)

        results: list[TrackMetadata] = []
        for idx, (path, existing) in enumerate(zip(audio_files, all_infos)):
            if cancel_flag:
                cancel_flag.check()

            matched_tr = self._match_track_to_release(existing, release_tracks, idx)

            if matched_tr:
                tr_title = str(matched_tr.get("title") or (matched_tr.get("recording") or {}).get("title") or existing["title"])
                tr_artist = self._extract_artist_credit(matched_tr) or release_artist or existing["artist"] or "Unknown Artist"
                try:
                    tr_num = int(matched_tr.get("position") or (idx + 1))
                except (TypeError, ValueError):
                    tr_num = idx + 1
                rec_mbid = str((matched_tr.get("recording") or {}).get("id") or "")
            elif recording and len(audio_files) == 1:
                tr_title = str(recording.get("title") or existing["title"] or path.stem)
                tr_artist = self._extract_artist_credit(recording) or release_artist or existing["artist"] or "Unknown Artist"
                tr_num = 1
                rec_mbid = str(recording.get("id") or "")
            else:
                tr_title = clean_title_guess(existing["title"] or path.stem)
                tr_artist = existing["artist"] or release_artist or artist_hint or "Unknown Artist"
                try:
                    tr_num = int(str(existing["track"]).split("/")[0]) if existing["track"] else (idx + 1)
                except ValueError:
                    tr_num = idx + 1
                rec_mbid = ""

            meta = TrackMetadata(
                title=tr_title,
                artist=tr_artist,
                album=release_album or clean_album_guess(existing["album"]) or album_hint or "Singles",
                track_number=tr_num,
                total_tracks=len(release_tracks) or len(audio_files),
                year=release_year or existing["year"][:4],
                genre=release_genre or existing["genre"],
                album_artist=release_artist or tr_artist,
                release_mbid=release_mbid,
                recording_mbid=rec_mbid,
                cover_art_bytes=cover_bytes,
            )
            self._write_tags(path, meta)
            results.append(meta)
            if progress_cb:
                progress_cb(0.55 + 0.45 * ((idx + 1) / len(audio_files)), f"Tagged {idx + 1}/{len(audio_files)}: {meta.title}")

        return results, cover_bytes

    @staticmethod
    def _write_tags(path: Path, meta: TrackMetadata) -> None:
        ext = path.suffix.lower()
        if ext == ".flac":
            audio = FLAC(path)
            audio["title"] = [meta.title]
            audio["artist"] = [meta.artist]
            audio["album"] = [meta.album]
            audio["tracknumber"] = [str(meta.track_number)]
            if meta.year:
                audio["date"] = [meta.year]
            if meta.genre:
                audio["genre"] = [meta.genre]
            if meta.album_artist:
                audio["albumartist"] = [meta.album_artist]
            if meta.cover_art_bytes:
                pic = Picture()
                pic.type = 3
                pic.mime = "image/jpeg"
                pic.desc = "Cover"
                pic.data = meta.cover_art_bytes
                audio.clear_pictures()
                audio.add_picture(pic)
            audio.save()
        elif ext == ".mp3":
            try:
                tags = ID3(path)
            except Exception:
                tags = ID3()
            tags["TIT2"] = TIT2(encoding=3, text=meta.title)
            tags["TPE1"] = TPE1(encoding=3, text=meta.artist)
            tags["TALB"] = TALB(encoding=3, text=meta.album)
            tags["TRCK"] = TRCK(encoding=3, text=str(meta.track_number))
            if meta.year:
                tags["TDRC"] = TDRC(encoding=3, text=meta.year)
            if meta.genre:
                tags["TCON"] = TCON(encoding=3, text=meta.genre)
            if meta.album_artist:
                tags["TPE2"] = TPE2(encoding=3, text=meta.album_artist)
            if meta.cover_art_bytes:
                tags.delall("APIC")
                tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=meta.cover_art_bytes))
            tags.save(path, v2_version=3)
        elif ext in {".m4a", ".mp4", ".alac"}:
            audio = MP4(path)
            audio["\xa9nam"] = [meta.title]
            audio["\xa9ART"] = [meta.artist]
            audio["\xa9alb"] = [meta.album]
            audio["trkn"] = [(meta.track_number, 0)]
            if meta.year:
                audio["\xa9day"] = [meta.year]
            if meta.genre:
                audio["\xa9gen"] = [meta.genre]
            if meta.cover_art_bytes:
                audio["covr"] = [MP4Cover(meta.cover_art_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
            audio.save()
        else:
            mf = mutagen.File(path, easy=True)
            if mf is not None:
                if mf.tags is None:
                    mf.add_tags()
                mf.tags["title"] = [meta.title]
                mf.tags["artist"] = [meta.artist]
                mf.tags["album"] = [meta.album]
                mf.tags["tracknumber"] = [str(meta.track_number)]
                if meta.year:
                    mf.tags["date"] = [meta.year]
                if meta.genre:
                    mf.tags["genre"] = [meta.genre]
                mf.save()
