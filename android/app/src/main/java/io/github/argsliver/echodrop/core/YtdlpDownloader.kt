package io.github.argsliver.echodrop.core

import android.content.Context
import android.net.Uri
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import org.json.JSONObject
import java.io.File

/**
 * On-device Parabolic / yt-dlp downloader powered by youtubedl-android (bundles Python, yt-dlp, FFmpeg, QuickJS).
 */
class YtdlpDownloader(private val context: Context) {

    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav")
    private val albumPrefixRe = Regex("^(?:Album|EP|Single)\\s*[-–—:]\\s*", RegexOption.IGNORE_CASE)

    fun isUrl(text: String): Boolean = text.trim().startsWith("http://", true) || text.trim().startsWith("https://", true)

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
        return when (status) {
            YoutubeDL.UpdateStatus.DONE -> "yt-dlp updated to latest version."
            YoutubeDL.UpdateStatus.ALREADY_UP_TO_DATE -> "yt-dlp is already up to date."
            else -> "yt-dlp update check finished."
        }
    }

    fun search(query: String, onProgress: (Float, String) -> Unit): List<SearchCandidate> {
        val target = if (isUrl(query)) query.trim() else "ytsearch6:${query.trim()}"
        onProgress(0.2f, "Querying yt-dlp for '${query.trim()}'...")

        val req = YoutubeDLRequest(target)
        req.addOption("--flat-playlist")
        req.addOption("--dump-json")
        req.addOption("--no-warnings")
        req.addOption("--ignore-errors")
        if (isUrl(query) && isRadioMixWatchUrl(query)) {
            req.addOption("--no-playlist")
        }

        val resp = YoutubeDL.getInstance().execute(req)
        val entries = resp.out.lineSequence()
            .map { it.trim() }
            .filter { it.startsWith("{") }
            .mapNotNull { runCatching { JSONObject(it) }.getOrNull() }
            .toList()

        if (entries.isEmpty() && isUrl(query)) {
            return listOf(
                SearchCandidate(
                    id = "ytdlp-url",
                    source = SourceMode.PARABOLIC_YTDLP,
                    title = query.trim(),
                    format = "web-audio",
                    url = query.trim(),
                )
            )
        }

        if (isUrl(query) && entries.size > 1) {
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
                    url = query.trim(),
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
                url = url.ifBlank { query.trim() },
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
        val fmt = audioFormat.lowercase().ifBlank { "flac" }
        val req = YoutubeDLRequest(candidate.url)
        req.addOption("--ignore-errors")
        req.addOption("--no-warnings")
        req.addOption("--retries", "5")
        req.addOption("--fragment-retries", "5")
        req.addOption("-f", "bestaudio/best")
        req.addOption("-x")
        req.addOption("--audio-format", fmt)
        req.addOption("--audio-quality", "0")
        req.addOption("--add-metadata")
        req.addOption("--embed-thumbnail")
        req.addOption("--convert-thumbnails", "jpg")
        req.addOption("-o", "${destDir.absolutePath}/%(playlist_index|01)02d - %(title).120B.%(ext)s")
        if (candidate.fileCount > 1 || isPlaylistUrl(candidate.url)) {
            req.addOption("--yes-playlist")
        } else if (isRadioMixWatchUrl(candidate.url)) {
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
