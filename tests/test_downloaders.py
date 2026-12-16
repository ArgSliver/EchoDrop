"""Tests for Parabolic/yt-dlp, slskd REST API, and Nicotine+ bridge downloaders."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from echodrop.core.config import EchoDropConfig
from echodrop.core.downloaders.nicotine import NicotineDownloader
from echodrop.core.downloaders.parabolic import ParabolicDownloader
from echodrop.core.downloaders.slskd import SlskdDownloader
from nicotine_plugin.echodrop_bridge import Plugin as NicotineBridgePlugin


def test_parabolic_command_and_parsing(tmp_path: Path) -> None:
    cfg = EchoDropConfig(
        parabolic_audio_format="flac",
        parabolic_cookies_browser="firefox",
        parabolic_watch_dir=str(tmp_path),
    )
    dl = ParabolicDownloader(cfg)

    search_cmd = dl.build_search_command("Board of Sound - Campfire")
    assert "--dump-json" in search_cmd
    assert "--cookies-from-browser" in search_cmd
    assert search_cmd[-1].startswith("ytsearch")

    dl_cmd = dl.build_download_command("https://example.com/album", tmp_path)
    assert "--audio-format" in dl_cmd
    assert "flac" in dl_cmd
    assert "--embed-thumbnail" in dl_cmd

    # Parse a multi-track playlist URL
    stdout = "\n".join(
        [
            json.dumps({"id": "a1", "title": "Track 1", "playlist_title": "Full Album", "playlist_uploader": "Band"}),
            json.dumps({"id": "a2", "title": "Track 2", "playlist_title": "Full Album", "playlist_uploader": "Band"}),
        ]
    )
    cands = dl.parse_search_json_lines(stdout, "https://music.youtube.com/playlist?list=PL123")
    assert len(cands) == 1
    assert cands[0].file_count == 2
    assert cands[0].album == "Full Album"

    # Scan Parabolic watch dir
    album = tmp_path / "Downloaded Album"
    album.mkdir()
    (album / "01 song.flac").write_bytes(b"fake")
    found = dl.scan_parabolic_watch_dir()
    assert found == [album]


def test_parabolic_appimage_ytdlp_and_ytmusic_urls(tmp_path: Path, monkeypatch) -> None:
    fake_appdir = tmp_path / "mount_echodrop"
    fake_py = fake_appdir / "usr" / "python" / "bin" / "python3"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_qjs = fake_appdir / "usr" / "bin" / "qjs"
    fake_qjs.parent.mkdir(parents=True)
    fake_qjs.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("ECHODROP_APPDIR", str(fake_appdir))

    cfg = EchoDropConfig(parabolic_audio_format="flac")
    dl = ParabolicDownloader(cfg)

    album_url = "https://music.youtube.com/playlist?list=OLAK5uy_test123"
    album_cmd = dl.build_download_command(album_url, tmp_path)
    assert album_cmd[:4] == [str(fake_py), "-I", "-m", "yt_dlp"]
    assert f"quickjs:{fake_qjs}" in album_cmd
    assert "--yes-playlist" in album_cmd

    radio_track_url = "https://music.youtube.com/watch?v=abc123&list=RDAMVMabc123"
    search_cmd = dl.build_search_command(radio_track_url)
    assert search_cmd[:4] == [str(fake_py), "-I", "-m", "yt_dlp"]
    assert f"quickjs:{fake_qjs}" in search_cmd
    assert "--no-playlist" in search_cmd
    dl_cmd = dl.build_download_command(radio_track_url, tmp_path)
    assert "--no-playlist" in dl_cmd


def test_resolve_ytm_mpreb_album_url(monkeypatch) -> None:
    import requests
    from echodrop.core.downloaders.parabolic import _resolve_ytm_album_url

    class FakeResp:
        ok = True
        text = '{"header":{"musicResponsiveHeaderRenderer":{}},"playlistId":"OLAK5uy_n1234567890abcdefghijkl"}'

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: FakeResp())
    resolved = _resolve_ytm_album_url("https://music.youtube.com/browse/MPREb_c4EcXQNvtk4")
    assert resolved == "https://music.youtube.com/playlist?list=OLAK5uy_n1234567890abcdefghijkl"
    assert _resolve_ytm_album_url("https://music.youtube.com/watch?v=abc") == "https://music.youtube.com/watch?v=abc"


def test_slskd_rank_search_and_download_with_mock_server(tmp_path: Path) -> None:
    dl_dir = tmp_path / "slskd_downloads"
    album_folder = dl_dir / "Great Album (FLAC)"
    album_folder.mkdir(parents=True)
    (album_folder / "01 Intro.flac").write_bytes(b"fLaCmock1")
    (album_folder / "02 Finale.flac").write_bytes(b"fLaCmock2")

    deleted_searches: list[str] = []

    class MockSlskdHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send_json(self, code: int, payload) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/api/v0/application":
                self._send_json(200, {"server": {"isConnected": True}, "version": {"current": "0.22.0"}})
            elif self.path.startswith("/api/v0/searches/") and self.path.endswith("/responses"):
                self._send_json(
                    200,
                    [
                        {
                            "username": "lossy_peer",
                            "hasFreeUploadSlot": False,
                            "queueLength": 50,
                            "uploadSpeed": 20000,
                            "files": [
                                {"filename": "Music\\Great Album\\01 Intro.mp3", "size": 3000000, "bitRate": 128}
                            ],
                        },
                        {
                            "username": "flac_peer",
                            "hasFreeUploadSlot": True,
                            "queueLength": 0,
                            "uploadSpeed": 1500000,
                            "files": [
                                {"filename": "Music\\Great Album (FLAC)\\01 Intro.flac", "size": 25000000},
                                {"filename": "Music\\Great Album (FLAC)\\02 Finale.flac", "size": 28000000},
                            ],
                        },
                    ],
                )
            elif self.path.startswith("/api/v0/searches/"):
                self._send_json(200, {"id": "s1", "isComplete": True, "responseCount": 2})
            elif self.path.startswith("/api/v0/transfers/downloads/"):
                self._send_json(
                    200,
                    {
                        "username": "flac_peer",
                        "directories": [
                            {
                                "directory": "Music\\Great Album (FLAC)",
                                "files": [
                                    {
                                        "filename": "Music\\Great Album (FLAC)\\01 Intro.flac",
                                        "state": "Completed, Succeeded",
                                        "percentComplete": 100.0,
                                    },
                                    {
                                        "filename": "Music\\Great Album (FLAC)\\02 Finale.flac",
                                        "state": "Completed, Succeeded",
                                        "percentComplete": 100.0,
                                    },
                                ],
                            }
                        ],
                    },
                )
            else:
                self._send_json(404, {})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/api/v0/searches":
                self._send_json(200, {"id": body.get("id", "s1")})
            elif self.path.startswith("/api/v0/transfers/downloads/"):
                self._send_json(201, {"queued": len(body)})
            else:
                self._send_json(404, {})

        def do_DELETE(self) -> None:
            deleted_searches.append(self.path)
            self.send_response(204)
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), MockSlskdHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg = EchoDropConfig(
            slskd_url=f"http://127.0.0.1:{port}",
            slskd_api_key="test-key",
            slskd_download_dir=str(dl_dir),
            slskd_prefer_lossless=True,
        )
        slskd = SlskdDownloader(cfg)
        ok, msg = slskd.health_check()
        assert ok is True
        assert "0.22.0" in msg

        cands = slskd.search("Great Album")
        assert len(cands) == 2
        # FLAC peer with free slot must rank #1
        assert cands[0].peer_username == "flac_peer"
        assert cands[0].format == "flac"
        assert cands[0].file_count == 2
        assert len(deleted_searches) == 1  # Search cleaned up in slskd

        stage = tmp_path / "stage"
        staged = slskd.download(cands[0], stage)
        assert len(staged) == 2
        assert {p.name for p in staged} == {"01 Intro.flac", "02 Finale.flac"}
    finally:
        server.shutdown()
        server.server_close()


def test_nicotine_bridge_and_scanner(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    nic_dl = tmp_path / "nicotine_dl"
    album = nic_dl / "Ambient Tapes"
    album.mkdir(parents=True)
    track = album / "01 Drift.flac"
    track.write_bytes(b"fLaCmock")

    # Simulate Nicotine+ plugin firing download_finished_notification
    plugin = NicotineBridgePlugin()
    plugin.download_finished_notification("peer42", "Music\\Ambient Tapes\\01 Drift.flac", str(track))

    cfg = EchoDropConfig(
        nicotine_download_dir=str(nic_dl),
        nicotine_bridge_dir=str(tmp_path / "cache" / "echodrop" / "nicotine_bridge"),
    )
    nic = NicotineDownloader(cfg)
    results = nic.search("Ambient")
    assert len(results) >= 1
    assert results[0].title == "Ambient Tapes"
    assert results[0].peer_username == "peer42"

    # Verify search trigger file was written to bridge requests dir
    reqs = list((Path(cfg.nicotine_bridge_dir) / "requests").glob("search-*.json"))
    assert len(reqs) == 1

    stage = tmp_path / "nic_stage"
    staged = nic.download(results[0], stage)
    assert len(staged) == 1
    assert staged[0].name == "01 Drift.flac"
