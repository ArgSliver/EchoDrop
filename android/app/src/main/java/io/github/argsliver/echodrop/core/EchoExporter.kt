package io.github.argsliver.echodrop.core

import android.content.Context
import android.net.Uri
import android.os.Environment
import androidx.documentfile.provider.DocumentFile
import java.io.File

/**
 * Exports Echo-Nano-sanitized tracks in strict sequential track order (01, 02, 03...)
 * either directly to a USB-C Snowsky Echo Nano / SD card via Storage Access Framework
 * or to /Music/EchoNano/ on device storage.
 */
class EchoExporter(private val context: Context) {

    fun exportOrdered(
        tracks: List<Pair<File, TrackMeta>>,
        settings: EchoDropSettings,
        onProgress: (Float, String) -> Unit,
    ): String {
        val sorted = tracks.sortedWith(compareBy({ it.second.album.lowercase() }, { it.second.trackNumber }, { it.second.title.lowercase() }))
        val treeUriStr = settings.exportTreeUri
        if (treeUriStr.isNotBlank()) {
            val tree = DocumentFile.fromTreeUri(context, Uri.parse(treeUriStr))
            if (tree != null && tree.canWrite()) {
                exportToSaf(sorted, tree, settings.folderTemplate, onProgress)
                return "${sorted.size} track(s) exported to ${settings.exportTreeLabel}"
            }
        }

        val musicBase = File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MUSIC),
            "EchoNano",
        )
        musicBase.mkdirs()
        val baseTime = System.currentTimeMillis()
        sorted.forEachIndexed { idx, (file, meta) ->
            val relParts = buildRelativeParts(meta, file.extension, settings.folderTemplate)
            var dir = musicBase
            for (part in relParts.dropLast(1)) {
                dir = File(dir, part)
            }
            dir.mkdirs()
            val outFile = File(dir, relParts.last())
            file.inputStream().use { input ->
                outFile.outputStream().use { output ->
                    input.copyTo(output)
                    output.fd.sync()
                }
            }
            // Monotonic mtimes for clean FAT32/exFAT track ordering
            outFile.setLastModified(baseTime + (idx + 1) * 2000L)
            onProgress((idx + 1).toFloat() / sorted.size, "Exported ${idx + 1}/${sorted.size}: ${outFile.name}")
        }
        return "${sorted.size} track(s) exported to ${musicBase.absolutePath}"
    }

    private fun exportToSaf(
        sorted: List<Pair<File, TrackMeta>>,
        root: DocumentFile,
        template: String,
        onProgress: (Float, String) -> Unit,
    ) {
        sorted.forEachIndexed { idx, (file, meta) ->
            val relParts = buildRelativeParts(meta, file.extension, template)
            var currentDir = root
            for (folderName in relParts.dropLast(1)) {
                currentDir = currentDir.findFile(folderName)?.takeIf { it.isDirectory }
                    ?: currentDir.createDirectory(folderName)
                    ?: throw RuntimeException("Cannot create folder '$folderName' on target storage")
            }
            val fileName = relParts.last()
            currentDir.findFile(fileName)?.delete()
            val mime = when (file.extension.lowercase()) {
                "flac" -> "audio/flac"
                "mp3" -> "audio/mpeg"
                "m4a" -> "audio/mp4"
                else -> "application/octet-stream"
            }
            val doc = currentDir.createFile(mime, fileName)
                ?: throw RuntimeException("Cannot create '$fileName' on target storage")
            context.contentResolver.openOutputStream(doc.uri, "wt")?.use { out ->
                file.inputStream().use { it.copyTo(out) }
                out.flush()
            } ?: throw RuntimeException("Cannot open output stream for '$fileName'")
            onProgress((idx + 1).toFloat() / sorted.size, "Exported ${idx + 1}/${sorted.size}: $fileName")
        }
    }

    private fun buildRelativeParts(meta: TrackMeta, ext: String, template: String): List<String> {
        val artist = EchoNanoSanitizer.sanitizeFatName(meta.artist, "Unknown Artist")
        val album = EchoNanoSanitizer.sanitizeFatName(meta.album, "Singles")
        val title = EchoNanoSanitizer.sanitizeFatName(meta.title, "Track")
        val trackPad = String.format("%02d", meta.trackNumber.coerceAtLeast(1))
        val formatted = template
            .replace("{artist}", artist)
            .replace("{album}", album)
            .replace("{title}", title)
            .replace("{track:02d}", trackPad)
            .replace("{track}", meta.trackNumber.toString())
        val parts = formatted.split('/').map { EchoNanoSanitizer.sanitizeFatName(it) }.filter { it.isNotBlank() }.toMutableList()
        if (parts.isEmpty()) {
            parts.addAll(listOf(artist, album, "$trackPad $title"))
        }
        parts[parts.lastIndex] = "${parts.last()}.${ext.lowercase()}"
        return parts
    }
}
