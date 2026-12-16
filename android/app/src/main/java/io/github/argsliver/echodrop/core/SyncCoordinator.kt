package io.github.argsliver.echodrop.core

import android.content.Intent
import android.media.MediaMetadataRetriever
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import io.github.argsliver.echodrop.EchoDropApp
import io.github.argsliver.echodrop.YtdlpInitState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.File
import java.util.UUID

enum class SyncOutcome {
    NONE,
    SUCCESS,
    FAILED,
    CANCELLED,
}

data class UiState(
    val settings: EchoDropSettings = EchoDropSettings(),
    val query: String = "",
    val busy: Boolean = false,
    val stageLabel: String = "Idle — paste an album, song, or URL",
    val progress: Float = 0f,
    val healthText: String = "Ready",
    val candidates: List<SearchCandidate> = emptyList(),
    val logs: List<String> = emptyList(),
    val lastOutcome: SyncOutcome = SyncOutcome.NONE,
)

/**
 * Application-scoped sync coordinator so closing/reopening MainActivity preserves live
 * download/sanitize/export progress, and optionally promotes active jobs to EchoSyncService.
 */
class SyncCoordinator(private val app: EchoDropApp) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val store = SettingsStore(app)
    private val ytdlp = YtdlpDownloader(app)
    private val mb = MusicBrainzClient()
    private val exporter = EchoExporter(app)

    private val _state = MutableStateFlow(UiState(settings = store.load()))
    val state: StateFlow<UiState> = _state

    private var activeJob: Job? = null
    private var activeProcessId: String? = null

    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav")
    private val trackPrefixRe = Regex("^\\s*(\\d{1,3})\\s*[-._)\\s]+\\s*(.+)$")
    private val urlInTextRe = Regex("""https?://\S+""", RegexOption.IGNORE_CASE)

    init {
        runCatching {
            val crashFile = File(app.filesDir, "last_crash.txt")
            if (crashFile.isFile) {
                val txt = crashFile.readText().trim()
                crashFile.delete()
                if (txt.isNotBlank()) {
                    appendLog("[Previous Crash Report]\n$txt")
                }
            }
        }
        scope.launch {
            app.initState.collect { st ->
                if (_state.value.settings.sourceMode == SourceMode.PARABOLIC_YTDLP) {
                    _state.update { it.copy(healthText = formatYtdlpState(st, it.settings.audioFormat)) }
                }
            }
        }
        refreshHealth()
    }

    private fun formatYtdlpState(st: YtdlpInitState, audioFormat: String): String = when (st) {
        is YtdlpInitState.Initializing -> "Initializing on-device yt-dlp + FFmpeg..."
        is YtdlpInitState.Updating -> "Updating on-device yt-dlp to latest..."
        is YtdlpInitState.Ready -> "yt-dlp ${st.version} + FFmpeg + QuickJS ready (${audioFormat.uppercase()})"
        is YtdlpInitState.Error -> "yt-dlp init error: ${st.message}"
    }

    private fun maybeStartBackgroundService() {
        if (_state.value.settings.backgroundSyncEnabled) {
            EchoSyncService.start(app)
        }
    }

    fun onQueryChanged(value: String) {
        _state.update { it.copy(query = value) }
    }

    fun onSharedText(text: String) {
        val raw = text.trim()
        val extracted = urlInTextRe.find(raw)?.value?.trimEnd('.', ',', ')', ']') ?: raw
        if (extracted.isNotBlank()) {
            _state.update { it.copy(query = extracted) }
            appendLog("Received shared link/query: $extracted")
        }
    }

    fun updateSettings(transform: (EchoDropSettings) -> EchoDropSettings) {
        val updated = transform(_state.value.settings)
        store.save(updated)
        _state.update { it.copy(settings = updated) }
        refreshHealth()
    }

    fun setExportTreeUri(uri: Uri) {
        runCatching {
            app.contentResolver.takePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION,
            )
        }
        val doc = DocumentFile.fromTreeUri(app, uri)
        val label = doc?.name?.ifBlank { uri.lastPathSegment } ?: uri.toString()
        updateSettings { it.copy(exportTreeUri = uri.toString(), exportTreeLabel = label) }
        appendLog("Export folder set to: $label")
    }

    fun refreshHealth() {
        scope.launch {
            val s = _state.value.settings
            val msg = when (s.sourceMode) {
                SourceMode.PARABOLIC_YTDLP -> formatYtdlpState(app.initState.value, s.audioFormat)
                SourceMode.SLSKD -> SlskdClient(s).healthCheck().second
            }
            _state.update { it.copy(healthText = msg) }
        }
    }

    fun updateYtDlpEngine() {
        if (_state.value.busy) return
        _state.update {
            it.copy(
                busy = true,
                stageLabel = "Updating on-device yt-dlp...",
                progress = 0.2f,
                lastOutcome = SyncOutcome.NONE,
            )
        }
        activeJob = scope.launch {
            try {
                app.awaitYtdlpReady()
                val res = ytdlp.updateYtDlp()
                appendLog(res)
                _state.update {
                    it.copy(busy = false, stageLabel = res, progress = 1f, lastOutcome = SyncOutcome.NONE)
                }
                refreshHealth()
            } catch (ce: CancellationException) {
                throw ce
            } catch (t: Throwable) {
                fail("yt-dlp update failed: ${t.message ?: t.javaClass.simpleName}")
            }
        }
    }

    fun cancelActive() {
        activeProcessId?.let { ytdlp.cancel(it) }
        activeJob?.cancel()
        activeJob = null
        _state.update {
            it.copy(
                busy = false,
                stageLabel = "Cancelled",
                progress = 0f,
                lastOutcome = SyncOutcome.CANCELLED,
            )
        }
        appendLog("Cancelled active task.")
    }

    fun search(autoGrabFirst: Boolean) {
        val q = _state.value.query.trim()
        if (q.isEmpty() || _state.value.busy) return
        val s = _state.value.settings
        _state.update {
            it.copy(
                busy = true,
                stageLabel = "Searching: ${q.take(45)}",
                progress = 0.05f,
                candidates = emptyList(),
                lastOutcome = SyncOutcome.NONE,
            )
        }
        appendLog("[Search] $q (${s.sourceMode.label})")
        if (autoGrabFirst) {
            maybeStartBackgroundService()
        }

        activeJob = scope.launch {
            try {
                if (s.sourceMode == SourceMode.PARABOLIC_YTDLP) {
                    if (!app.ytdlpReady) {
                        updateProgress(0.05f, "Waiting for yt-dlp engine to finish starting...")
                        app.awaitYtdlpReady()
                    }
                }
                val results = when (s.sourceMode) {
                    SourceMode.PARABOLIC_YTDLP -> ytdlp.search(q) { p, m -> updateProgress(p * 0.15f, m) }
                    SourceMode.SLSKD -> SlskdClient(s).search(q) { p, m -> updateProgress(p * 0.25f, m) }
                }
                _state.update { it.copy(candidates = results) }
                appendLog("[Search] Found ${results.size} result(s).")
                if (results.isEmpty()) {
                    _state.update {
                        it.copy(
                            busy = false,
                            stageLabel = "No results found.",
                            progress = 0f,
                            lastOutcome = if (autoGrabFirst) SyncOutcome.FAILED else SyncOutcome.NONE,
                        )
                    }
                    return@launch
                }
                if (autoGrabFirst) {
                    runCandidateSync(results.first(), q)
                } else {
                    _state.update {
                        it.copy(
                            busy = false,
                            stageLabel = "Found ${results.size} result(s) — tap one to sync.",
                            progress = 1f,
                            lastOutcome = SyncOutcome.NONE,
                        )
                    }
                }
            } catch (ce: CancellationException) {
                throw ce
            } catch (t: Throwable) {
                fail("Search failed: ${t.message ?: t.javaClass.simpleName}")
            }
        }
    }

    fun grabCandidate(candidate: SearchCandidate) {
        if (_state.value.busy) return
        val q = _state.value.query.trim()
        _state.update {
            it.copy(
                busy = true,
                stageLabel = "Starting: ${candidate.title.take(45)}",
                progress = 0.05f,
                lastOutcome = SyncOutcome.NONE,
            )
        }
        maybeStartBackgroundService()
        activeJob = scope.launch {
            try {
                if (candidate.source == SourceMode.PARABOLIC_YTDLP) {
                    app.awaitYtdlpReady()
                }
                runCandidateSync(candidate, q)
            } catch (ce: CancellationException) {
                throw ce
            } catch (t: Throwable) {
                fail("Pipeline failed: ${t.message ?: t.javaClass.simpleName}")
            }
        }
    }

    fun sanitizeLocalFolder(treeUri: Uri) {
        if (_state.value.busy) return
        _state.update {
            it.copy(
                busy = true,
                stageLabel = "Staging local folder...",
                progress = 0.05f,
                lastOutcome = SyncOutcome.NONE,
            )
        }
        maybeStartBackgroundService()
        activeJob = scope.launch {
            val stageDir = File(app.cacheDir, "local-${UUID.randomUUID().toString().take(8)}").apply { mkdirs() }
            try {
                val root = DocumentFile.fromTreeUri(app, treeUri)
                    ?: throw RuntimeException("Cannot read selected folder")
                val staged = mutableListOf<File>()
                collectSafAudio(root, stageDir, staged)
                if (staged.isEmpty()) throw RuntimeException("No supported audio files found in selected folder.")
                processStagedFiles(staged, queryHint = root.name.orEmpty(), stageDir = stageDir, baseProgress = 0.15f)
            } catch (ce: CancellationException) {
                throw ce
            } catch (t: Throwable) {
                fail("Local sanitize failed: ${t.message ?: t.javaClass.simpleName}")
            } finally {
                stageDir.deleteRecursively()
            }
        }
    }

    private fun collectSafAudio(dir: DocumentFile, dest: File, out: MutableList<File>) {
        for (doc in dir.listFiles()) {
            if (doc.isDirectory) {
                collectSafAudio(doc, dest, out)
            } else if (doc.isFile) {
                val name = doc.name ?: continue
                val ext = name.substringAfterLast('.', "").lowercase()
                if (ext !in audioExts) continue
                val local = File(dest, name)
                app.contentResolver.openInputStream(doc.uri)?.use { inp ->
                    local.outputStream().use { inp.copyTo(it) }
                }
                out += local
            }
        }
    }

    private fun runCandidateSync(candidate: SearchCandidate, queryHint: String) {
        val s = _state.value.settings
        if (candidate.source == SourceMode.SLSKD) {
            updateProgress(0.4f, "Queueing download on slskd server...")
            val msg = SlskdClient(s).enqueueDownload(candidate)
            appendLog("[slskd] $msg")
            _state.update {
                it.copy(busy = false, stageLabel = msg, progress = 1f, lastOutcome = SyncOutcome.SUCCESS)
            }
            return
        }

        val jobId = UUID.randomUUID().toString().take(8)
        val stageDir = File(app.cacheDir, "job-$jobId").apply { mkdirs() }
        activeProcessId = jobId
        try {
            val workers = s.parallelDownloads.coerceIn(1, 4)
            updateProgress(0.15f, "Downloading ${candidate.title.take(40)} (${s.audioFormat.uppercase()})...")
            val files = ytdlp.download(candidate, stageDir, s.audioFormat, jobId, workers) { p, msg ->
                updateProgress(0.15f + p * 0.45f, msg)
            }
            appendLog("[Download] Downloaded ${files.size} track(s).")
            processStagedFiles(
                files = files,
                queryHint = queryHint.takeIf { !ytdlp.isUrl(it) }.orEmpty().ifBlank { candidate.album.ifBlank { candidate.title } },
                candidateArtist = candidate.artist,
                candidateAlbum = candidate.album,
                stageDir = stageDir,
                baseProgress = 0.60f,
            )
        } finally {
            activeProcessId = null
            stageDir.deleteRecursively()
        }
    }

    private fun readAnyAudioTags(file: File): Pair<Map<String, String>, ByteArray?> {
        if (file.extension.equals("flac", true)) {
            return EchoNanoSanitizer.readFlacBasicTags(file)
        }
        val tags = mutableMapOf<String, String>()
        var art: ByteArray? = null
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE)?.takeIf { it.isNotBlank() }?.let { tags["title"] = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST)?.takeIf { it.isNotBlank() }?.let { tags["artist"] = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUM)?.takeIf { it.isNotBlank() }?.let { tags["album"] = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_CD_TRACK_NUMBER)?.takeIf { it.isNotBlank() }?.let { tags["tracknumber"] = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_YEAR)?.takeIf { it.isNotBlank() }?.let { tags["date"] = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_GENRE)?.takeIf { it.isNotBlank() }?.let { tags["genre"] = it }
            art = retriever.embeddedPicture
        } catch (_: Exception) {
            // Best-effort metadata read; filename parsing still works
        } finally {
            runCatching { retriever.release() }
        }
        return tags to art
    }

    private fun processStagedFiles(
        files: List<File>,
        queryHint: String,
        candidateArtist: String = "",
        candidateAlbum: String = "",
        stageDir: File,
        baseProgress: Float,
    ) {
        val s = _state.value.settings
        val parsedList = files.mapIndexed { idx, file ->
            val (tags, embeddedArt) = readAnyAudioTags(file)
            val stem = file.nameWithoutExtension
            val m = trackPrefixRe.matchEntire(stem)
            val guessTrack = tags["tracknumber"]?.let { EchoNanoSanitizer.parsePlainTrackNumber(it, idx + 1).first }
                ?: m?.groupValues?.get(1)?.toIntOrNull()
                ?: (idx + 1)
            val guessTitle = tags["title"]?.ifBlank { null } ?: m?.groupValues?.get(2)?.trim() ?: stem
            val guessArtist = tags["artist"].orEmpty().removeSuffix(" - Topic").trim()
            val guessAlbum = mb.cleanAlbumGuess(tags["album"].orEmpty())
            Triple(file, TrackMeta(guessTitle, guessArtist, guessAlbum, guessTrack, tags["date"].orEmpty(), tags["genre"].orEmpty()), embeddedArt)
        }

        val artistHint = parsedList.map { it.second.artist.substringBefore(",").trim() }.filter { it.isNotBlank() }
            .groupingBy { it }.eachCount().maxByOrNull { it.value }?.key
            ?: candidateArtist.removeSuffix(" - Topic").trim().ifBlank { queryHint.substringBefore(" - ", "").trim() }
        val albumHint = parsedList.map { it.second.album }.filter { it.isNotBlank() }
            .groupingBy { it }.eachCount().maxByOrNull { it.value }?.key
            ?: mb.cleanAlbumGuess(candidateAlbum.ifBlank { queryHint.substringAfter(" - ", queryHint) })
        val localTitles = parsedList.map { it.second.title }

        updateProgress(baseProgress + 0.04f, "Tagging via MusicBrainz: $artistHint — $albumHint")
        val mbMatch = mb.lookupRelease(artistHint, albumHint, localTitles, files.size, s.fetchCoverArt)
        if (mbMatch != null) {
            appendLog("[MusicBrainz] Matched: ${mbMatch.artist} — ${mbMatch.album} (${mbMatch.year})")
        } else {
            appendLog("[MusicBrainz] Keeping clean embedded tags ($artistHint — $albumHint).")
        }

        val sidecarCover = stageDir.walkTopDown()
            .filter { it.isFile && it.extension.lowercase() in setOf("jpg", "jpeg", "png", "webp") }
            .firstOrNull()
            ?.let { runCatching { it.readBytes() }.getOrNull() }
        val rawCover = mbMatch?.coverBytes ?: parsedList.firstNotNullOfOrNull { it.third } ?: sidecarCover
        val resizedCover = if (rawCover != null && s.echoSanitizeEnabled) {
            EchoNanoSanitizer.toBaselineJpeg(rawCover, maxSize = s.echoCoverSize)
        } else {
            null
        }

        val total = parsedList.size.coerceAtLeast(1)
        val ready = mutableListOf<Pair<File, TrackMeta>>()
        var id3Fixed = 0
        parsedList.forEachIndexed { idx, (file, existing, _) ->
            val mbTr = mbMatch?.tracks?.minByOrNull { (pos, title) ->
                val sim = mb.textSimilarity(existing.title, title)
                val posBonus = if (pos == existing.trackNumber) 0.35 else 0.0
                -(sim + posBonus)
            }
            val finalMeta = TrackMeta(
                title = mbTr?.second?.ifBlank { existing.title } ?: existing.title,
                artist = mbMatch?.artist?.ifBlank { existing.artist } ?: existing.artist.ifBlank { artistHint.ifBlank { "Unknown Artist" } },
                album = mbMatch?.album?.ifBlank { existing.album } ?: existing.album.ifBlank { albumHint.ifBlank { "Singles" } },
                trackNumber = mbTr?.first ?: existing.trackNumber,
                year = mbMatch?.year?.ifBlank { existing.year } ?: existing.year,
                genre = mbMatch?.genre?.ifBlank { existing.genre } ?: existing.genre,
                albumArtist = mbMatch?.artist ?: artistHint,
                coverJpeg = resizedCover?.first,
            )
            updateProgress(
                baseProgress + 0.12f + (idx.toFloat() / total) * 0.12f,
                "Sanitizing ${idx + 1}/$total: ${finalMeta.title.take(40)}",
            )
            if (s.echoSanitizeEnabled) {
                when (file.extension.lowercase()) {
                    "flac" -> {
                        if (EchoNanoSanitizer.writeCleanFlac(file, finalMeta, s.echoKeepAlbumArtist, resizedCover)) {
                            id3Fixed++
                        }
                    }
                    "mp3" -> EchoNanoSanitizer.writeCleanMp3Id3v23(file, finalMeta, s.echoKeepAlbumArtist, resizedCover?.first)
                }
            }
            ready += file to finalMeta
        }

        val exportBase = (baseProgress + 0.25f).coerceAtMost(0.85f)
        updateProgress(exportBase, "Exporting for Snowsky Echo Nano...")
        val summary = exporter.exportOrdered(ready, s) { p, msg ->
            updateProgress(exportBase + p * (0.99f - exportBase), msg)
        }
        val extra = if (id3Fixed > 0) " (fixed $id3Fixed FLAC ID3 header(s))" else ""
        appendLog("[Done] $summary$extra")
        _state.update {
            it.copy(
                busy = false,
                stageLabel = "Done! $summary",
                progress = 1f,
                lastOutcome = SyncOutcome.SUCCESS,
            )
        }
    }

    private fun updateProgress(progress: Float, message: String) {
        _state.update { it.copy(progress = progress.coerceIn(0f, 1f), stageLabel = message) }
    }

    private fun appendLog(line: String) {
        _state.update { it.copy(logs = (it.logs + line).takeLast(60)) }
    }

    private fun fail(message: String) {
        appendLog("[Error] $message")
        _state.update {
            it.copy(
                busy = false,
                stageLabel = message,
                progress = 0f,
                lastOutcome = SyncOutcome.FAILED,
            )
        }
    }
}
