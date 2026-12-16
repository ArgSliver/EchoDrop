package io.github.argsliver.echodrop.core

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.documentfile.provider.DocumentFile
import java.io.File

/**
 * Exports Echo-Nano-sanitized tracks in strict sequential track order (01, 02, 03...)
 * either directly to a USB-C Snowsky Echo Nano / SD card via Storage Access Framework
 * or to /Music/EchoNano/ via MediaStore (Android 10+ Scoped Storage safe).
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

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            exportToMediaStore(sorted, settings.folderTemplate, onProgress)
            return "${sorted.size} track(s) exported to /Music/EchoNano"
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

    private fun mimeForExt(ext: String): String = when (ext.lowercase()) {
        "flac" -> "audio/flac"
        "mp3" -> "audio/mpeg"
        "m4a" -> "audio/mp4"
        "opus" -> "audio/opus"
        "ogg" -> "audio/ogg"
        "wav" -> "audio/wav"
        else -> "application/octet-stream"
    }

    private fun exportToMediaStore(
        sorted: List<Pair<File, TrackMeta>>,
        template: String,
        onProgress: (Float, String) -> Unit,
    ) {
        val resolver = context.contentResolver
        val collection = MediaStore.Audio.Media.EXTERNAL_CONTENT_URI
        sorted.forEachIndexed { idx, (file, meta) ->
            val relParts = buildRelativeParts(meta, file.extension, template)
            val subFolders = relParts.dropLast(1).joinToString("/")
            val relativePath = if (subFolders.isNotBlank()) {
                "${Environment.DIRECTORY_MUSIC}/EchoNano/$subFolders/"
            } else {
                "${Environment.DIRECTORY_MUSIC}/EchoNano/"
            }
            val displayName = relParts.last()
            val mime = mimeForExt(file.extension)

            // Replace any existing MediaStore entry owned by EchoDrop at the same path
            runCatching {
                resolver.delete(
                    collection,
                    "${MediaStore.Audio.Media.RELATIVE_PATH} = ? AND ${MediaStore.Audio.Media.DISPLAY_NAME} = ?",
                    arrayOf(relativePath, displayName),
                )
            }

            val values = ContentValues().apply {
                put(MediaStore.Audio.Media.DISPLAY_NAME, displayName)
                put(MediaStore.Audio.Media.MIME_TYPE, mime)
                put(MediaStore.Audio.Media.RELATIVE_PATH, relativePath)
                put(MediaStore.Audio.Media.IS_MUSIC, 1)
                put(MediaStore.Audio.Media.IS_PENDING, 1)
            }
            val itemUri = resolver.insert(collection, values)
                ?: throw RuntimeException("Cannot create '$displayName' in /Music/EchoNano")
            try {
                resolver.openOutputStream(itemUri, "wt")?.use { out ->
                    file.inputStream().use { it.copyTo(out) }
                    out.flush()
                } ?: throw RuntimeException("Cannot write '$displayName' to MediaStore")
                val doneValues = ContentValues().apply {
                    put(MediaStore.Audio.Media.IS_PENDING, 0)
                }
                resolver.update(itemUri, doneValues, null, null)
            } catch (e: Exception) {
                runCatching { resolver.delete(itemUri, null, null) }
                throw e
            }
            onProgress((idx + 1).toFloat() / sorted.size, "Exported ${idx + 1}/${sorted.size}: $displayName")
        }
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
            val mime = mimeForExt(file.extension)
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
