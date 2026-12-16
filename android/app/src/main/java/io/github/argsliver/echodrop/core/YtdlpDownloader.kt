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
import java.util.concurrent.TimeUnit

/**
 * On-device Parabolic / yt-dlp downloader powered by youtubedl-android (bundles Python, yt-dlp, FFmpeg, QuickJS).
 */
class YtdlpDownloader(private val context: Context) {

    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav")
    private val albumPrefixRe = Regex("^(?:Album|EP|Single)\\s*[-–—:]\\s*", RegexOption.IGNORE_CASE)
    private val mprebBrowseRe = Regex("""music\.youtube\.com/browse/(MPREb_[A-Za-z0-9_-]+)""", RegexOption.IGNORE_CASE)
    private val olakPlaylistRe = Regex("""OLAK5uy_[A-Za-z0-9_-]{20,}""")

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
            val uploader = entries.first().optString("playlist_uploader").ifBlank { entries.first().optString("uploader") }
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
                )
            )
        }

        return entries.mapIndexed { idx, obj ->
            var url = obj.optString("webpage_url").ifBlank { obj.optString("url") }
            val id = obj.optString("id", idx.toString())
            if (url.isNotBlank() && !url.startsWith("http")) {
                url = "https://www.youtube.com/watch?v=$id"
            }
            SearchCandidate(
                id = "ytdlp-$id",
                source = SourceMode.PARABOLIC_YTDLP,
                title = obj.optString("title", "Untitled"),
                artist = obj.optString("artist").ifBlank { obj.optString("uploader") },
                album = albumPrefixRe.replace(obj.optString("album"), "").trim(),
                format = "web-audio",
                fileCount = 1,
                url = url.ifBlank { resolvedUrl },
            )
        }
    }

    fun download(
        candidate: SearchCandidate,
        destDir: File,
        audioFormat: String,
        processId: String,
        onProgress: (Float, String) -> Unit,
    ): List<File> {
        destDir.mkdirs()
        val resolvedUrl = if (isUrl(candidate.url)) normalizeUrl(candidate.url) else candidate.url
        val fmt = audioFormat.lowercase().ifBlank { "flac" }
        val req = YoutubeDLRequest(resolvedUrl)
        req.addOption("--ignore-errors")
        req.addOption("--no-warnings")
        req.addOption("--retries", "5")
        req.addOption("--fragment-retries", "5")
        req.addOption("-f", "bestaudio/best")
        req.addOption("-x")
        req.addOption("--audio-format", fmt)
        req.addOption("--audio-quality", "0")
        req.addOption("--add-metadata")
        // Write thumbnail as a sidecar JPG rather than --embed-thumbnail (which requires
        // mutagen/metaflac for FLAC and fails inside youtubedl-android). EchoNanoSanitizer
        // embeds resized baseline JPEG artwork cleanly into every FLAC/MP3 afterwards.
        req.addOption("--write-thumbnail")
        req.addOption("--convert-thumbnails", "jpg")
        req.addOption("-o", "${destDir.absolutePath}/%(playlist_index|01)02d - %(title).120B.%(ext)s")
        if (candidate.fileCount > 1 || isPlaylistUrl(resolvedUrl)) {
            req.addOption("--yes-playlist")
        } else if (isRadioMixWatchUrl(resolvedUrl)) {
            req.addOption("--no-playlist")
        }

        YoutubeDL.getInstance().execute(req, processId) { progress, _, line ->
            val p = if (progress >= 0f) (progress / 100f).coerceIn(0f, 1f) else 0.3f
            val msg = line?.trim()?.take(90)?.ifBlank { "Downloading..." } ?: "Downloading (${progress.toInt()}%)..."
            onProgress(p, msg)
        }

        val audioFiles = destDir.walkTopDown()
            .filter { it.isFile && it.extension.lowercase() in audioExts }
            .sortedBy { it.name }
            .toList()

        if (audioFiles.isEmpty()) {
            throw RuntimeException("yt-dlp finished, but no audio files were downloaded.")
        }
        return audioFiles
    }

    fun cancel(processId: String) {
        runCatching { YoutubeDL.getInstance().destroyProcessById(processId) }
    }
}
