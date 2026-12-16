"""End-to-end EchoDrop pipeline orchestrator."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Callable

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import BaseDownloader, CancelFlag, CancelledError, DownloaderError
from echodrop.core.downloaders.nicotine import NicotineDownloader
from echodrop.core.downloaders.parabolic import ParabolicDownloader
from echodrop.core.downloaders.slskd import SlskdDownloader
from echodrop.core.exporter import EchoNanoExporter
from echodrop.core.models import (
    JobStage,
    PipelineEvent,
    SanitizeReport,
    SearchCandidate,
    SourceBackend,
    TaggerBackend,
)
from echodrop.core.sanitizer import EchoNanoSanitizer
from echodrop.core.taggers.musicbrainz import MusicBrainzTagger
from echodrop.core.taggers.picard import PicardCliTagger

EventCallback = Callable[[PipelineEvent], None]


class EchoDropPipeline:
    """Runs Search -> Download -> MusicBrainz/Picard Tag -> Echo Nano Sanitize -> Export."""

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config
        self.parabolic = ParabolicDownloader(config)
        self.slskd = SlskdDownloader(config)
        self.nicotine = NicotineDownloader(config)
        self.mb_tagger = MusicBrainzTagger(config)
        self.picard_tagger = PicardCliTagger(config)
        self.sanitizer = EchoNanoSanitizer(config)
        self.exporter = EchoNanoExporter(config)

    def get_downloader(self, source: SourceBackend) -> BaseDownloader:
        if source == SourceBackend.PARABOLIC:
            return self.parabolic
        if source == SourceBackend.SLSKD:
            return self.slskd
        if source == SourceBackend.NICOTINE:
            return self.nicotine
        return self.slskd

    def check_source_health(self, source: SourceBackend) -> tuple[bool, str]:
        if source == SourceBackend.SLSKD_NICOTINE:
            s_ok, s_msg = self.slskd.health_check()
            n_ok, n_msg = self.nicotine.health_check()
            if s_ok and n_ok:
                return True, f"slskd + Nicotine+ ready ({s_msg})"
            if s_ok:
                return True, f"slskd ready; Nicotine+ optional ({n_msg})"
            if n_ok:
                return True, f"Nicotine+ ready (slskd offline: {s_msg})"
            return False, f"Neither slskd nor Nicotine+ ready: {s_msg}"
        return self.get_downloader(source).health_check()

    def search(
        self,
        query: str,
        source: SourceBackend,
        event_cb: EventCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[SearchCandidate]:
        job_id = str(uuid.uuid4())[:8]

        def emit(progress: float, msg: str) -> None:
            if event_cb:
                event_cb(PipelineEvent(job_id=job_id, stage=JobStage.SEARCHING, progress=progress, message=msg))

        if source == SourceBackend.SLSKD_NICOTINE:
            results: list[SearchCandidate] = []
            # Check Nicotine+ completed local folders first
            nic_results = self.nicotine.scan_completed_downloads(query)
            results.extend(nic_results)
            s_ok, _ = self.slskd.health_check()
            if s_ok:
                slsk_results = self.slskd.search(query, progress_cb=emit, cancel_flag=cancel_flag)
                results.extend(slsk_results)
            else:
                # Also trigger Nicotine+ bridge search
                if query.strip():
                    self.nicotine.send_search_request(query)
                emit(1.0, f"slskd offline; showing {len(nic_results)} Nicotine+ folder(s) & sent Nicotine+ search.")
            return results

        downloader = self.get_downloader(source)
        return downloader.search(query, progress_cb=emit, cancel_flag=cancel_flag)

    def run_for_candidate(
        self,
        candidate: SearchCandidate,
        query_hint: str = "",
        destination_root: Path | None = None,
        event_cb: EventCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> PipelineEvent:
        """Download a candidate, tag via MusicBrainz/Picard, sanitize for Echo Nano, and export."""
        job_id = str(uuid.uuid4())[:8]
        stage_dir = Path(self.config.staging_dir).expanduser() / f"job-{job_id}"
        stage_dir.mkdir(parents=True, exist_ok=True)

        def emit(stage: JobStage, progress: float, message: str, **kwargs) -> PipelineEvent:
            evt = PipelineEvent(job_id=job_id, stage=stage, progress=progress, message=message, **kwargs)
            if event_cb:
                event_cb(evt)
            return evt

        try:
            # 1. Download
            downloader = self.get_downloader(candidate.source)
            emit(JobStage.DOWNLOADING, 0.05, f"Starting download: {candidate.title}")
            downloaded = downloader.download(
                candidate,
                stage_dir,
                progress_cb=lambda p, m: emit(JobStage.DOWNLOADING, 0.05 + p * 0.40, m),
                cancel_flag=cancel_flag,
            )

            # 2. Tag + Sanitize + Export
            return self._process_staged_files(
                job_id=job_id,
                stage_dir=stage_dir,
                audio_files=downloaded,
                query_hint=query_hint or candidate.album or candidate.title,
                destination_root=destination_root,
                emit=emit,
                cancel_flag=cancel_flag,
                base_progress=0.45,
            )
        except CancelledError as exc:
            return emit(JobStage.CANCELLED, 0.0, str(exc), error=str(exc))
        except (DownloaderError, Exception) as exc:
            return emit(JobStage.FAILED, 0.0, f"Pipeline failed: {exc}", error=str(exc))
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    def process_local_path(
        self,
        input_path: Path,
        query_hint: str = "",
        destination_root: Path | None = None,
        event_cb: EventCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> PipelineEvent:
        """Tag, Echo-Nano-sanitize, and export an existing local audio file or album folder."""
        job_id = str(uuid.uuid4())[:8]
        stage_dir = Path(self.config.staging_dir).expanduser() / f"local-{job_id}"
        stage_dir.mkdir(parents=True, exist_ok=True)

        def emit(stage: JobStage, progress: float, message: str, **kwargs) -> PipelineEvent:
            evt = PipelineEvent(job_id=job_id, stage=stage, progress=progress, message=message, **kwargs)
            if event_cb:
                event_cb(evt)
            return evt

        try:
            if not input_path.exists():
                raise FileNotFoundError(f"Path not found: {input_path}")

            emit(JobStage.QUEUED, 0.05, f"Staging '{input_path.name}'...")
            if input_path.is_file():
                sources = [input_path] if input_path.suffix.lower() in AUDIO_EXTENSIONS else []
            else:
                sources = sorted(p for p in input_path.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)

            if not sources:
                raise ValueError(f"No supported audio files found in {input_path}")

            staged: list[Path] = []
            for src in sources:
                dst = stage_dir / src.name
                shutil.copy2(src, dst)
                staged.append(dst)

            return self._process_staged_files(
                job_id=job_id,
                stage_dir=stage_dir,
                audio_files=staged,
                query_hint=query_hint or (input_path.stem if input_path.is_file() else input_path.name),
                destination_root=destination_root,
                emit=emit,
                cancel_flag=cancel_flag,
                base_progress=0.10,
            )
        except CancelledError as exc:
            return emit(JobStage.CANCELLED, 0.0, str(exc), error=str(exc))
        except Exception as exc:
            return emit(JobStage.FAILED, 0.0, f"Processing failed: {exc}", error=str(exc))
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    def _process_staged_files(
        self,
        job_id: str,
        stage_dir: Path,
        audio_files: list[Path],
        query_hint: str,
        destination_root: Path | None,
        emit,
        cancel_flag: CancelFlag | None,
        base_progress: float,
    ) -> PipelineEvent:
        span = 1.0 - base_progress
        tag_start = base_progress
        san_start = base_progress + span * 0.40
        exp_start = base_progress + span * 0.72

        # Tagging step (MusicBrainz / Picard)
        tagger_mode = TaggerBackend(self.config.tagger_backend)
        cover_bytes: bytes | None = None
        emit(JobStage.TAGGING, tag_start, f"Tagging {len(audio_files)} file(s) with MusicBrainz...")

        if tagger_mode == TaggerBackend.PICARD_CLI:
            ok, msg = self.picard_tagger.tag_directory(
                stage_dir,
                progress_cb=lambda p, m: emit(JobStage.TAGGING, tag_start + p * (span * 0.38), m),
                cancel_flag=cancel_flag,
            )
            if not ok:
                emit(JobStage.TAGGING, san_start - 0.02, f"Picard notice: {msg} — continuing with existing tags.")
        elif tagger_mode == TaggerBackend.BOTH:
            ok, msg = self.picard_tagger.tag_directory(
                stage_dir,
                progress_cb=lambda p, m: emit(JobStage.TAGGING, tag_start + p * (span * 0.25), m),
                cancel_flag=cancel_flag,
            )
            if not ok:
                emit(JobStage.TAGGING, tag_start + span * 0.25, f"Picard unavailable ({msg}); using built-in MusicBrainz...")
                _, cover_bytes = self.mb_tagger.tag_files(
                    audio_files,
                    query_hint=query_hint,
                    progress_cb=lambda p, m: emit(JobStage.TAGGING, tag_start + span * (0.25 + p * 0.15), m),
                    cancel_flag=cancel_flag,
                )
        else:
            _, cover_bytes = self.mb_tagger.tag_files(
                audio_files,
                query_hint=query_hint,
                progress_cb=lambda p, m: emit(JobStage.TAGGING, tag_start + p * (span * 0.38), m),
                cancel_flag=cancel_flag,
            )

        # Refresh file list in case Picard renamed files inside stage_dir
        current_files = sorted(
            p for p in stage_dir.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
        )

        # Echo Nano sanitization step
        sanitize_report = SanitizeReport()
        if self.config.echo_sanitize_enabled:
            emit(JobStage.SANITIZING, san_start, "Sanitizing tags & baseline JPEG art for Snowsky Echo Nano...")
            sanitize_report = self.sanitizer.sanitize_directory(
                stage_dir,
                fallback_cover=cover_bytes,
                progress_cb=lambda p, m: emit(JobStage.SANITIZING, san_start + p * (span * 0.30), m),
                cancel_flag=cancel_flag,
            )

        # Export step
        emit(JobStage.EXPORTING, exp_start, "Exporting clean files in sequential track order...")
        export_result = self.exporter.export_files(
            current_files,
            destination_root=destination_root,
            progress_cb=lambda p, m: emit(JobStage.EXPORTING, exp_start + p * (span * 0.26), m),
            cancel_flag=cancel_flag,
        )

        summary = (
            f"Done! Exported {len(export_result.exported_files)} track(s) to {export_result.destination_dir} "
            f"(cleaned {sanitize_report.extra_tags_removed} bloat tags, "
            f"{sanitize_report.covers_converted} baseline JPEG covers, "
            f"{sanitize_report.id3_on_flac_stripped} FLAC ID3 fixes)."
        )
        return emit(
            JobStage.COMPLETED,
            1.0,
            summary,
            cover_bytes=cover_bytes,
            export_result=export_result,
            sanitize_report=sanitize_report,
        )
