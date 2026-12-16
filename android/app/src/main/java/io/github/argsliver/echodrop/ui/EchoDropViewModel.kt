package io.github.argsliver.echodrop.ui

import android.app.Application
import android.content.Intent
import android.media.MediaMetadataRetriever
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import io.github.argsliver.echodrop.EchoDropApp
import io.github.argsliver.echodrop.YtdlpInitState
import io.github.argsliver.echodrop.core.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.File
import java.util.UUID

data class UiState(
    val settings: EchoDropSettings = EchoDropSettings(),
    val query: String = "",
    val busy: Boolean = false,
    val stageLabel: String = "Idle — paste an album, song, or URL",
    val progress: Float = 0f,
    val healthText: String = "Ready",
    val candidates: List<SearchCandidate> = emptyList(),
    val logs: List<String> = emptyList(),
)

class EchoDropViewModel(application: Application) : AndroidViewModel(application) {

    private val store = SettingsStore(application)
    private val ytdlp = YtdlpDownloader(application)
    private val mb = MusicBrainzClient()
    private val exporter = EchoExporter(application)

    private val _state = MutableStateFlow(UiState(settings = store.load()))
    val state: StateFlow<UiState> = _state

    private var activeJob: Job? = null
    private var activeProcessId: String? = null

    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav")
    private val trackPrefixRe = Regex("^\\s*(\\d{1,3})\\s*[-._)\\s]+\\s*(.+)$")

    private val urlInTextRe = Regex("""https?://\S+""", RegexOption.IGNORE_CASE)

    init {
        val app = getApplication<EchoDropApp>()
        // If a previous session crashed unexpectedly, surface its stacktrace in the Activity Log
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
        viewModelScope.launch {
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
        val app = getApplication<Application>()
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
        viewModelScope.launch(Dispatchers.IO) {
            val s = _state.value.settings
            val msg = when (s.sourceMode) {
                SourceMode.PARABOLIC_YTDLP -> {
                    val app = getApplication<EchoDropApp>()
                    formatYtdlpState(app.initState.value, s.audioFormat)
                }
                SourceMode.SLSKD -> SlskdClient(s).healthCheck().second
            }
            _state.update { it.copy(healthText = msg) }
        }
    }

    fun updateYtDlpEngine() {
        if (_state.value.busy) return
        _state.update { it.copy(busy = true, stageLabel = "Updating on-device yt-dlp...", progress = 0.2f) }
        activeJob = viewModelScope.launch(Dispatchers.IO) {
            try {
                getApplication<EchoDropApp>().awaitYtdlpReady()
                val res = ytdlp.updateYtDlp()
                appendLog(res)
                _state.update { it.copy(busy = false, stageLabel = res, progress = 1f) }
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
        _state.update { it.copy(busy = false, stageLabel = "Cancelled", progress = 0f) }
        appendLog("Cancelled active task.")
    }

    fun search(autoGrabFirst: Boolean) {
        val q = _state.value.query.trim()
        if (q.isEmpty() || _state.value.busy) return
        val s = _state.value.settings
        _state.update { it.copy(busy = true, stageLabel = "Searching...", progress = 0.08f, candidates = emptyList()) }
        appendLog("[Search] $q (${s.sourceMode.label})")

        activeJob = viewModelScope.launch(Dispatchers.IO) {
            try {
                if (s.sourceMode == SourceMode.PARABOLIC_YTDLP) {
                    val app = getApplication<EchoDropApp>()
                    if (!app.ytdlpReady) {
                        updateProgress(0.05f, "Waiting for yt-dlp engine to finish starting...")
                        app.awaitYtdlpReady()
                    }
                }
                val results = when (s.sourceMode) {
                    SourceMode.PARABOLIC_YTDLP -> ytdlp.search(q) { p, m -> updateProgress(p * 0.2f, m) }
                    SourceMode.SLSKD -> SlskdClient(s).search(q) { p, m -> updateProgress(p * 0.3f, m) }
                }
                _state.update { it.copy(candidates = results) }
                appendLog("[Search] Found ${results.size} result(s).")
                if (results.isEmpty()) {
                    _state.update { it.copy(busy = false, stageLabel = "No results found.", progress = 0f) }
                    return@launch
                }
                if (autoGrabFirst) {
                    runCandidateSync(results.first(), q)
                } else {
                    _state.update { it.copy(busy = false, stageLabel = "Found ${results.size} result(s) — tap one to sync.", progress = 1f) }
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
        _state.update { it.copy(busy = true, stageLabel = "Starting: ${candidate.title}", progress = 0.05f) }
        activeJob = viewModelScope.launch(Dispatchers.IO) {
            try {
                if (candidate.source == SourceMode.PARABOLIC_YTDLP) {
                    getApplication<EchoDropApp>().awaitYtdlpReady()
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
        _state.update { it.copy(busy = true, stageLabel = "Staging local folder...", progress = 0.05f) }
        activeJob = viewModelScope.launch(Dispatchers.IO) {
            val app = getApplication<Application>()
            val stageDir = File(app.cacheDir, "local-${UUID.randomUUID().toString().take(8)}").apply { mkdirs() }
            try {
                val root = DocumentFile.fromTreeUri(app, treeUri)
                    ?: throw RuntimeException("Cannot read selected folder")
                val staged = mutableListOf<File>()
                collectSafAudio(app, root, stageDir, staged)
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

    private fun collectSafAudio(app: Application, dir: DocumentFile, dest: File, out: MutableList<File>) {
        for (doc in dir.listFiles()) {
            if (doc.isDirectory) {
                collectSafAudio(app, doc, dest, out)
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
            _state.update { it.copy(busy = false, stageLabel = msg, progress = 1f) }
            return
        }

        val app = getApplication<Application>()
        val jobId = UUID.randomUUID().toString().take(8)
        val stageDir = File(app.cacheDir, "job-$jobId").apply { mkdirs() }
        activeProcessId = jobId
        try {
            val workers = s.parallelDownloads.coerceIn(1, 4)
            updateProgress(0.15f, "Downloading audio (${s.audioFormat.uppercase()}, ${workers}x parallel)...")
            val files = ytdlp.download(candidate, stageDir, s.audioFormat, jobId, workers) { p, msg ->
                updateProgress(0.15f + p * 0.40f, msg)
            }
            appendLog("[Download] Downloaded ${files.size} track(s).")
            processStagedFiles(
                files = files,
                queryHint = queryHint.takeIf { !ytdlp.isUrl(it) }.orEmpty().ifBlank { candidate.album.ifBlank { candidate.title } },
                candidateArtist = candidate.artist,
                candidateAlbum = candidate.album,
                stageDir = stageDir,
                baseProgress = 0.55f,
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

        updateProgress(baseProgress + 0.05f, "Looking up '$artistHint - $albumHint' on MusicBrainz...")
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

        updateProgress(baseProgress + 0.22f, "Sanitizing for Snowsky Echo Nano...")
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

        updateProgress(baseProgress + 0.35f, "Exporting sequentially for Snowsky Echo Nano...")
        val summary = exporter.exportOrdered(ready, s) { p, msg ->
            updateProgress(baseProgress + 0.35f + p * (0.65f - baseProgress).coerceAtLeast(0.1f), msg)
        }
        val extra = if (id3Fixed > 0) " (fixed $id3Fixed FLAC ID3 header(s))" else ""
        appendLog("[Done] $summary$extra")
        _state.update { it.copy(busy = false, stageLabel = "Done! $summary", progress = 1f) }
    }

    private fun updateProgress(progress: Float, message: String) {
        _state.update { it.copy(progress = progress.coerceIn(0f, 1f), stageLabel = message) }
    }

    private fun appendLog(line: String) {
        _state.update { it.copy(logs = (it.logs + line).takeLast(60)) }
    }

    private fun fail(message: String) {
        appendLog("[Error] $message")
        _state.update { it.copy(busy = false, stageLabel = message, progress = 0f) }
    }
}
