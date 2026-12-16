package io.github.argsliver.echodrop.core

import android.content.Context
import android.net.Uri
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Callable
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * On-device Parabolic / yt-dlp downloader powered by youtubedl-android (bundles Python, yt-dlp, FFmpeg, QuickJS).
 * Supports concurrent multi-track album downloading, native MPREb_ -> OLAK5uy_ album resolution,
 * and fast mobile FFmpeg presets.
 */
class YtdlpDownloader(private val context: Context) {

    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav")
    private val albumPrefixRe = Regex("^(?:Album|EP|Single)\\s*[-–—:]\\s*", RegexOption.IGNORE_CASE)
    private val mprebBrowseRe = Regex("""music\.youtube\.com/browse/(MPREb_[A-Za-z0-9_-]+)""", RegexOption.IGNORE_CASE)
    private val olakPlaylistRe = Regex("""OLAK5uy_[A-Za-z0-9_-]{20,}""")

    private val activeProcesses = ConcurrentHashMap.newKeySet<String>()
    private val cancelled = AtomicBoolean(false)

    private val http = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    fun isUrl(text: String): Boolean = text.trim().startsWith("http://", true) || text.trim().startsWith("https://", true)

    /**
     * Resolves YouTube Music album browse URLs (https://music.youtube.com/browse/MPREb_...)
     * into canonical album playlist URLs (https://music.youtube.com/playlist?list=OLAK5uy_...)
     * so album extraction works reliably across all yt-dlp versions.
     */
    fun normalizeUrl(rawUrl: String): String {
        val trimmed = rawUrl.trim()
        val match = mprebBrowseRe.find(trimmed) ?: return trimmed
        val browseId = match.groupValues[1]

        // 1. Try YouTube Music InnerTube browse API
        runCatching {
            val payload = JSONObject()
                .put(
                    "context",
                    JSONObject().put(
                        "client",
                        JSONObject()
                            .put("clientName", "WEB_REMIX")
                            .put("clientVersion", "1.20260101.01.00")
                            .put("hl", "en")
                            .put("gl", "US"),
                    ),
                )
                .put("browseId", browseId)
                .toString()

            val req = Request.Builder()
                .url("https://music.youtube.com/youtubei/v1/browse?prettyPrint=false")
                .header("User-Agent", "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
                .header("Origin", "https://music.youtube.com")
                .header("Referer", "https://music.youtube.com/")
                .post(payload.toRequestBody("application/json; charset=utf-8".toMediaType()))
                .build()

            http.newCall(req).execute().use { resp ->
                if (resp.isSuccessful) {
                    val body = resp.body?.string().orEmpty()
                    val olak = olakPlaylistRe.find(body)?.value
                    if (!olak.isNullOrBlank()) {
                        return "https://music.youtube.com/playlist?list=$olak"
                    }
                }
            }
        }

        // 2. Fallback: fetch browse HTML page and extract OLAK5uy_ playlist ID
        runCatching {
            val req = Request.Builder()
                .url("https://music.youtube.com/browse/$browseId")
                .header("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
                .header("Accept-Language", "en-US,en;q=0.9")
                .build()
            http.newCall(req).execute().use { resp ->
                if (resp.isSuccessful) {
                    val body = resp.body?.string().orEmpty()
                    val olak = olakPlaylistRe.find(body)?.value
                    if (!olak.isNullOrBlank()) {
                        return "https://music.youtube.com/playlist?list=$olak"
                    }
                }
            }
        }

        return trimmed
    }

    private fun isRadioMixWatchUrl(url: String): Boolean {
        val uri = runCatching { Uri.parse(url.trim()) }.getOrNull() ?: return false
        val path = uri.path.orEmpty()
        val list = uri.getQueryParameter("list").orEmpty()
        return path.contains("watch") && (list.startsWith("RD") || list.startsWith("LM"))
    }

    private fun isPlaylistUrl(url: String): Boolean {
        val uri = runCatching { Uri.parse(url.trim()) }.getOrNull() ?: return false
        val path = uri.path.orEmpty()
        val list = uri.getQueryParameter("list").orEmpty()
        return path.contains("/playlist") || path.contains("/browse/") || path.contains("/album/") ||
            (list.isNotBlank() && !list.startsWith("RD") && !list.startsWith("LM"))
    }

    private fun resolveEntryUrl(obj: JSONObject): String {
        val rawUrl = obj.optString("webpage_url").ifBlank { obj.optString("url") }
        val id = obj.optString("id")
        return when {
            rawUrl.startsWith("http://", true) || rawUrl.startsWith("https://", true) -> rawUrl
            id.isNotBlank() -> "https://music.youtube.com/watch?v=$id"
            else -> ""
        }
    }

    fun updateYtDlp(): String {
        val status = YoutubeDL.getInstance().updateYoutubeDL(context, YoutubeDL.UpdateChannel.STABLE)
        val ver = runCatching { YoutubeDL.getInstance().version(context) }.getOrNull().orEmpty()
        val suffix = if (ver.isNotBlank()) " ($ver)" else ""
        return when (status) {
            YoutubeDL.UpdateStatus.DONE -> "yt-dlp updated$suffix."
            YoutubeDL.UpdateStatus.ALREADY_UP_TO_DATE -> "yt-dlp is already up to date$suffix."
            else -> "yt-dlp update check finished$suffix."
        }
    }

    fun search(query: String, onProgress: (Float, String) -> Unit): List<SearchCandidate> {
        val cleanQuery = query.trim()
        val resolvedUrl = if (isUrl(cleanQuery)) {
            if (mprebBrowseRe.containsMatchIn(cleanQuery)) {
                onProgress(0.1f, "Resolving YouTube Music album link...")
            }
            normalizeUrl(cleanQuery)
        } else {
            cleanQuery
        }
        val target = if (isUrl(resolvedUrl)) resolvedUrl else "ytsearch6:$cleanQuery"
        onProgress(0.25f, "Querying yt-dlp for '$resolvedUrl'...")

        val req = YoutubeDLRequest(target)
        req.addOption("--flat-playlist")
        req.addOption("--dump-json")
        req.addOption("--no-warnings")
        req.addOption("--ignore-errors")
        if (isUrl(resolvedUrl) && isRadioMixWatchUrl(resolvedUrl)) {
            req.addOption("--no-playlist")
        }

        val resp = YoutubeDL.getInstance().execute(req)
        val entries = resp.out.lineSequence()
            .map { it.trim() }
            .filter { it.startsWith("{") }
            .mapNotNull { runCatching { JSONObject(it) }.getOrNull() }
            .toList()

        if (entries.isEmpty() && isUrl(resolvedUrl)) {
            return listOf(
                SearchCandidate(
                    id = "ytdlp-url",
                    source = SourceMode.PARABOLIC_YTDLP,
                    title = resolvedUrl,
                    format = "web-audio",
                    url = resolvedUrl,
                )
            )
        }

        if (isUrl(resolvedUrl) && entries.size > 1) {
            val rawPl = entries.first().optString("playlist_title").ifBlank { entries.first().optString("album", "Album") }
            val cleanPl = albumPrefixRe.replace(rawPl, "").trim().ifBlank { rawPl }
            val uploader = entries.first().optString("playlist_uploader").ifBlank {
                entries.first().optString("uploader").ifBlank { entries.first().optString("channel") }
            }.removeSuffix(" - Topic").trim()
            val trackItems = entries.mapIndexedNotNull { idx, obj ->
                val url = resolveEntryUrl(obj)
                val title = obj.optString("title").ifBlank { "Track ${idx + 1}" }
                if (url.isNotBlank()) PlaylistTrack(idx + 1, title, url) else null
            }
            return listOf(
                SearchCandidate(
                    id = "ytdlp-pl-${entries.first().optString("playlist_id", "0")}",
                    source = SourceMode.PARABOLIC_YTDLP,
                    title = cleanPl,
                    artist = uploader,
                    album = cleanPl,
                    format = "web-audio",
                    fileCount = entries.size,
                    url = resolvedUrl,
                    trackItems = trackItems,
                )
            )
        }

        return entries.mapIndexed { idx, obj ->
            val url = resolveEntryUrl(obj)
            val id = obj.optString("id", idx.toString())
            val artist = obj.optString("artist").ifBlank {
                obj.optString("uploader").ifBlank { obj.optString("channel") }
            }.removeSuffix(" - Topic").trim()
            SearchCandidate(
                id = "ytdlp-$id",
                source = SourceMode.PARABOLIC_YTDLP,
                title = obj.optString("title", "Untitled"),
                artist = artist,
                album = albumPrefixRe.replace(obj.optString("album"), "").trim(),
                format = "web-audio",
                fileCount = 1,
                url = url.ifBlank { resolvedUrl },
            )
        }
    }

    private fun buildAudioRequest(
        url: String,
        outputTemplate: String,
        audioFormat: String,
        writeThumbnail: Boolean,
        isPlaylist: Boolean,
    ): YoutubeDLRequest {
        val fmt = audioFormat.lowercase().ifBlank { "flac" }
        val req = YoutubeDLRequest(url)
        req.addOption("--ignore-errors")
        req.addOption("--no-warnings")
        req.addOption("--no-mtime")
        req.addOption("--concurrent-fragments", "4")
        req.addOption("--retries", "4")
        req.addOption("--fragment-retries", "4")

        // Pick native stream container when matching (M4A avoids re-encoding completely!)
        val selector = when (fmt) {
            "m4a" -> "bestaudio[ext=m4a]/bestaudio/best"
            else -> "bestaudio/best"
        }
        req.addOption("-f", selector)
        req.addOption("-x")
        req.addOption("--audio-format", fmt)

        when (fmt) {
            // Fast transparent VBR MP3 (~190-220 kbps, much faster than CBR 320k for YT Music)
            "mp3" -> req.addOption("--audio-quality", "2")
            // Fast FLAC compression level 1 (~3x faster on mobile ARM CPUs, near-identical size)
            "flac" -> {
                req.addOption("--audio-quality", "0")
                req.addOption("--postprocessor-args", "ExtractAudio+ffmpeg_o:-compression_level 1 -threads 2")
            }
            else -> req.addOption("--audio-quality", "0")
        }

        req.addOption("--add-metadata")
        // Write thumbnail ONLY once (without --convert-thumbnails jpg) because Android's
        // BitmapFactory natively decodes WebP/JPG/PNG in EchoNanoSanitizer without spawning FFmpeg.
        if (writeThumbnail) {
            req.addOption("--write-thumbnail")
        }
        req.addOption("-o", outputTemplate)
        if (isPlaylist) {
            req.addOption("--yes-playlist")
        } else {
            req.addOption("--no-playlist")
        }
        return req
    }

    fun download(
        candidate: SearchCandidate,
        destDir: File,
        audioFormat: String,
        processId: String,
        parallelism: Int = 2,
        onProgress: (Float, String) -> Unit,
    ): List<File> {
        destDir.mkdirs()
        cancelled.set(false)
        activeProcesses.clear()

        val workers = parallelism.coerceIn(1, 4)
        if (candidate.trackItems.size > 1) {
            return downloadTracksInParallel(candidate.trackItems, destDir, audioFormat, processId, workers, onProgress)
        }

        val resolvedUrl = if (isUrl(candidate.url)) normalizeUrl(candidate.url) else candidate.url
        val isPl = candidate.fileCount > 1 || isPlaylistUrl(resolvedUrl)
        val req = buildAudioRequest(
            url = resolvedUrl,
            outputTemplate = "${destDir.absolutePath}/%(playlist_index|01)02d - %(title).120B.%(ext)s",
            audioFormat = audioFormat,
            writeThumbnail = true,
            isPlaylist = isPl,
        )

        val shortTitle = candidate.title.take(45).ifBlank { "audio" }
        activeProcesses.add(processId)
        try {
            YoutubeDL.getInstance().execute(req, processId) { progress, _, _ ->
                val p = if (progress >= 0f) (progress / 100f).coerceIn(0f, 1f) else 0.3f
                val pctStr = if (progress >= 0f) " (${progress.toInt()}%)" else ""
                onProgress(p, "Downloading: $shortTitle$pctStr")
            }
        } finally {
            activeProcesses.remove(processId)
        }

        val audioFiles = collectAudioFiles(destDir)
        if (audioFiles.isEmpty()) {
            throw RuntimeException("yt-dlp finished, but no audio files were downloaded.")
        }
        return audioFiles
    }

    private fun downloadTracksInParallel(
        tracks: List<PlaylistTrack>,
        destDir: File,
        audioFormat: String,
        baseProcessId: String,
        workers: Int,
        onProgress: (Float, String) -> Unit,
    ): List<File> {
        val total = tracks.size
        val completed = AtomicInteger(0)
        val failed = AtomicInteger(0)
        val pool = Executors.newFixedThreadPool(workers)

        onProgress(0.02f, "Downloading 1/$total: ${tracks.first().title.take(45)}")

        try {
            val futures = tracks.map { track ->
                pool.submit(Callable {
                    if (cancelled.get()) return@Callable
                    val pid = "$baseProcessId-t${track.index}"
                    val prefix = String.format("%02d", track.index)
                    val shortTitle = track.title.take(42)
                    val req = buildAudioRequest(
                        url = track.url,
                        outputTemplate = "${destDir.absolutePath}/$prefix - %(title).120B.%(ext)s",
                        audioFormat = audioFormat,
                        // Only download 1 thumbnail for the album — avoids redundant FFmpeg/IO on tracks 2..N
                        writeThumbnail = (track.index == 1),
                        isPlaylist = false,
                    )
                    activeProcesses.add(pid)
                    try {
                        val doneSoFar = completed.get()
                        onProgress(
                            (doneSoFar.toFloat() / total.toFloat()).coerceAtLeast(0.02f),
                            "Downloading ${doneSoFar + 1}/$total: $shortTitle",
                        )
                        YoutubeDL.getInstance().execute(req, pid, null)
                        val done = completed.incrementAndGet()
                        onProgress(
                            done.toFloat() / total.toFloat(),
                            "Downloaded $done/$total: $shortTitle",
                        )
                    } catch (e: Exception) {
                        if (!cancelled.get()) {
                            failed.incrementAndGet()
                            val done = completed.incrementAndGet()
                            onProgress(
                                done.toFloat() / total.toFloat(),
                                "Skipped ${track.index}/$total: $shortTitle",
                            )
                        }
                    } finally {
                        activeProcesses.remove(pid)
                    }
                })
            }
            for (f in futures) {
                if (cancelled.get()) break
                runCatching { f.get() }
            }
        } finally {
            pool.shutdownNow()
        }

        if (cancelled.get()) {
            throw RuntimeException("Download cancelled.")
        }

        val audioFiles = collectAudioFiles(destDir)
        if (audioFiles.isEmpty()) {
            throw RuntimeException("yt-dlp finished, but no audio files were downloaded (${failed.get()} failed).")
        }
        return audioFiles
    }

    private fun collectAudioFiles(destDir: File): List<File> =
        destDir.walkTopDown()
            .filter { it.isFile && it.extension.lowercase() in audioExts }
            .sortedBy { it.name }
            .toList()

    fun cancel(processId: String) {
        cancelled.set(true)
        val ids = activeProcesses.toList() + processId
        for (id in ids) {
            runCatching { YoutubeDL.getInstance().destroyProcessById(id) }
        }
        activeProcesses.clear()
    }
}
