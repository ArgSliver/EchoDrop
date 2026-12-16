package io.github.argsliver.echodrop.core

import android.content.Context

enum class SourceMode(val label: String) {
    PARABOLIC_YTDLP("Parabolic / yt-dlp (No Torrent)"),
    SLSKD("slskd Server (Soulseek)"),
}

data class PlaylistTrack(
    val index: Int,
    val title: String,
    val url: String,
)

data class EchoDropSettings(
    val sourceMode: SourceMode = SourceMode.PARABOLIC_YTDLP,
    val audioFormat: String = "flac",
    val parallelDownloads: Int = 2,
    val backgroundSyncEnabled: Boolean = true,
    val slskdUrl: String = "http://192.168.1.10:5030",
    val slskdApiKey: String = "",
    val slskdPreferLossless: Boolean = true,
    val fetchCoverArt: Boolean = true,
    val echoSanitizeEnabled: Boolean = true,
    val echoCoverSize: Int = 500,
    val echoKeepAlbumArtist: Boolean = false,
    val folderTemplate: String = "{artist}/{album}/{track:02d} {title}",
    val exportTreeUri: String = "",
    val exportTreeLabel: String = "Default (/Music/EchoNano)",
)

class SettingsStore(context: Context) {
    private val prefs = context.getSharedPreferences("echodrop_prefs", Context.MODE_PRIVATE)

    fun load(): EchoDropSettings {
        val modeName = prefs.getString("source_mode", SourceMode.PARABOLIC_YTDLP.name)
        val mode = runCatching { SourceMode.valueOf(modeName ?: "") }.getOrDefault(SourceMode.PARABOLIC_YTDLP)
        return EchoDropSettings(
            sourceMode = mode,
            audioFormat = prefs.getString("audio_format", "flac") ?: "flac",
            parallelDownloads = prefs.getInt("parallel_downloads", 2).coerceIn(1, 4),
            backgroundSyncEnabled = prefs.getBoolean("background_sync_enabled", true),
            slskdUrl = prefs.getString("slskd_url", "http://192.168.1.10:5030") ?: "http://192.168.1.10:5030",
            slskdApiKey = prefs.getString("slskd_api_key", "") ?: "",
            slskdPreferLossless = prefs.getBoolean("slskd_prefer_lossless", true),
            fetchCoverArt = prefs.getBoolean("fetch_cover_art", true),
            echoSanitizeEnabled = prefs.getBoolean("echo_sanitize_enabled", true),
            echoCoverSize = prefs.getInt("echo_cover_size", 500),
            echoKeepAlbumArtist = prefs.getBoolean("echo_keep_album_artist", false),
            folderTemplate = prefs.getString("folder_template", "{artist}/{album}/{track:02d} {title}")
                ?: "{artist}/{album}/{track:02d} {title}",
            exportTreeUri = prefs.getString("export_tree_uri", "") ?: "",
            exportTreeLabel = prefs.getString("export_tree_label", "Default (/Music/EchoNano)")
                ?: "Default (/Music/EchoNano)",
        )
    }

    fun save(s: EchoDropSettings) {
        prefs.edit()
            .putString("source_mode", s.sourceMode.name)
            .putString("audio_format", s.audioFormat)
            .putInt("parallel_downloads", s.parallelDownloads.coerceIn(1, 4))
            .putBoolean("background_sync_enabled", s.backgroundSyncEnabled)
            .putString("slskd_url", s.slskdUrl)
            .putString("slskd_api_key", s.slskdApiKey)
            .putBoolean("slskd_prefer_lossless", s.slskdPreferLossless)
            .putBoolean("fetch_cover_art", s.fetchCoverArt)
            .putBoolean("echo_sanitize_enabled", s.echoSanitizeEnabled)
            .putInt("echo_cover_size", s.echoCoverSize)
            .putBoolean("echo_keep_album_artist", s.echoKeepAlbumArtist)
            .putString("folder_template", s.folderTemplate)
            .putString("export_tree_uri", s.exportTreeUri)
            .putString("export_tree_label", s.exportTreeLabel)
            .apply()
    }
}

data class SearchCandidate(
    val id: String,
    val source: SourceMode,
    val title: String,
    val artist: String = "",
    val album: String = "",
    val format: String = "",
    val fileCount: Int = 1,
    val totalSizeBytes: Long = 0L,
    val peerUsername: String = "",
    val hasFreeSlot: Boolean = true,
    val queueLength: Int = 0,
    val score: Double = 0.0,
    val url: String = "",
    val trackItems: List<PlaylistTrack> = emptyList(),
    val remoteFiles: List<Pair<String, Long>> = emptyList(),
) {
    val subtitle: String
        get() = buildList {
            if (artist.isNotBlank()) add(artist)
            if (format.isNotBlank()) add(format.uppercase())
            if (fileCount > 1) add("$fileCount tracks")
            if (totalSizeBytes > 0) add(String.format("%.1f MB", totalSizeBytes / (1024.0 * 1024.0)))
            if (peerUsername.isNotBlank()) {
                val slot = if (hasFreeSlot) "free slot" else "queue $queueLength"
                add("@$peerUsername ($slot)")
            }
        }.joinToString(" · ")
}

data class TrackMeta(
    val title: String,
    val artist: String,
    val album: String,
    val trackNumber: Int,
    val year: String = "",
    val genre: String = "",
    val albumArtist: String = "",
    val coverJpeg: ByteArray? = null,
)

data class SanitizeReport(
    val filesProcessed: Int = 0,
    val id3OnFlacStripped: Int = 0,
    val coversConverted: Int = 0,
    val trackNumbersFixed: Int = 0,
)
