package io.github.argsliver.echodrop.core

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.charset.StandardCharsets

/**
 * Pure-Kotlin Snowsky Echo Nano metadata & baseline JPEG sanitizer for FLAC and MP3.
 *
 * - Strips prepended ID3v2 / trailing ID3v1 headers from FLAC files.
 * - Rewrites FLAC metadata blocks to keep ONLY clean core Vorbis comments + 1 baseline JPEG PICTURE.
 * - Rewrites MP3 tags strictly as ID3v2.3 with plain integer TRCK + 1 baseline JPEG APIC.
 * - Sanitizes FAT32/exFAT-illegal path components.
 */
object EchoNanoSanitizer {

    private val FAT_ILLEGAL = Regex("[<>:\"/\\\\|?*\\x00-\\x1F]")
    private val MULTI_SPACE = Regex("\\s+")
    private val TRACK_NUM_RE = Regex("(\\d+)")

    fun sanitizeFatName(raw: String, fallback: String = "Unknown"): String {
        val cleaned = MULTI_SPACE.replace(FAT_ILLEGAL.replace(raw, "_"), " ").trim(' ', '.')
        return if (cleaned.isBlank()) fallback else cleaned.take(120)
    }

    fun parsePlainTrackNumber(raw: String?, fallback: Int = 1): Pair<Int, Boolean> {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty()) return fallback to false
        val hadFractionOrPad = text.contains('/') || (text.length > 1 && text.startsWith("0"))
        val num = TRACK_NUM_RE.find(text)?.groupValues?.get(1)?.toIntOrNull() ?: return fallback to false
        return num to (hadFractionOrPad || num.toString() != text)
    }

    /** Convert any image bytes to baseline RGB JPEG <= maxSize x maxSize using Android Skia Bitmap. */
    fun toBaselineJpeg(imageBytes: ByteArray, maxSize: Int = 500, quality: Int = 88): Triple<ByteArray, Int, Int>? {
        val decoded = BitmapFactory.decodeByteArray(imageBytes, 0, imageBytes.size) ?: return null
        val limit = maxSize.coerceIn(128, 1000)
        val scale = minOf(1.0f, limit.toFloat() / maxOf(decoded.width, decoded.height).toFloat())
        val targetW = (decoded.width * scale).toInt().coerceAtLeast(1)
        val targetH = (decoded.height * scale).toInt().coerceAtLeast(1)
        val scaled = if (scale < 1.0f) {
            Bitmap.createScaledBitmap(decoded, targetW, targetH, true)
        } else {
            decoded
        }
        // Flatten alpha onto white RGB canvas
        val rgb = Bitmap.createBitmap(scaled.width, scaled.height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(rgb)
        canvas.drawColor(Color.WHITE)
        canvas.drawBitmap(scaled, 0f, 0f, null)

        val out = ByteArrayOutputStream()
        rgb.compress(Bitmap.CompressFormat.JPEG, quality.coerceIn(60, 95), out)
        val w = rgb.width
        val h = rgb.height
        rgb.recycle()
        if (scaled !== decoded) scaled.recycle()
        decoded.recycle()
        return Triple(out.toByteArray(), w, h)
    }

    /** Strip prepended ID3v2 header (and trailing ID3v1) from raw FLAC bytes. */
    fun stripId3FromFlacBytes(data: ByteArray): Pair<ByteArray, Boolean> {
        var result = data
        var stripped = false
        if (result.size >= 14 && result[0] == 'I'.code.toByte() && result[1] == 'D'.code.toByte() && result[2] == '3'.code.toByte()) {
            val flags = result[5].toInt() and 0xFF
            val b0 = result[6].toInt() and 0xFF
            val b1 = result[7].toInt() and 0xFF
            val b2 = result[8].toInt() and 0xFF
            val b3 = result[9].toInt() and 0xFF
            if (b0 < 0x80 && b1 < 0x80 && b2 < 0x80 && b3 < 0x80) {
                val tagSize = (b0 shl 21) or (b1 shl 14) or (b2 shl 7) or b3
                val total = 10 + tagSize + if ((flags and 0x10) != 0) 10 else 0
                if (total + 4 <= result.size && isFlacMagic(result, total)) {
                    result = result.copyOfRange(total, result.size)
                    stripped = true
                }
            }
        }
        // Trailing ID3v1 (128 bytes starting with "TAG")
        if (result.size > 132 && isFlacMagic(result, 0)) {
            val tail = result.size - 128
            if (result[tail] == 'T'.code.toByte() && result[tail + 1] == 'A'.code.toByte() && result[tail + 2] == 'G'.code.toByte()) {
                result = result.copyOfRange(0, tail)
                stripped = true
            }
        }
        return result to stripped
    }

    private fun isFlacMagic(data: ByteArray, offset: Int): Boolean {
        return offset + 4 <= data.size &&
            data[offset] == 'f'.code.toByte() &&
            data[offset + 1] == 'L'.code.toByte() &&
            data[offset + 2] == 'a'.code.toByte() &&
            data[offset + 3] == 'C'.code.toByte()
    }

    /** Extract existing basic Vorbis comments + embedded picture from a FLAC file. */
    fun readFlacBasicTags(file: File): Pair<Map<String, String>, ByteArray?> {
        val raw = stripId3FromFlacBytes(file.readBytes()).first
        if (!isFlacMagic(raw, 0)) return emptyMap<String, String>() to null
        val tags = mutableMapOf<String, String>()
        var picture: ByteArray? = null
        var pos = 4
        while (pos + 4 <= raw.size) {
            val header = raw[pos].toInt() and 0xFF
            val isLast = (header and 0x80) != 0
            val blockType = header and 0x7F
            val len = ((raw[pos + 1].toInt() and 0xFF) shl 16) or
                ((raw[pos + 2].toInt() and 0xFF) shl 8) or
                (raw[pos + 3].toInt() and 0xFF)
            pos += 4
            if (pos + len > raw.size) break
            if (blockType == 4) {
                parseVorbisComments(raw, pos, len, tags)
            } else if (blockType == 6 && picture == null) {
                picture = parseFlacPictureData(raw, pos, len)
            }
            pos += len
            if (isLast) break
        }
        return tags to picture
    }

    private fun parseVorbisComments(data: ByteArray, start: Int, len: Int, out: MutableMap<String, String>) {
        if (len < 8) return
        val bb = ByteBuffer.wrap(data, start, len).order(ByteOrder.LITTLE_ENDIAN)
        val vendorLen = bb.int
        if (vendorLen < 0 || bb.remaining() < vendorLen + 4) return
        bb.position(bb.position() + vendorLen)
        val count = bb.int
        for (i in 0 until count.coerceIn(0, 500)) {
            if (bb.remaining() < 4) break
            val entryLen = bb.int
            if (entryLen < 0 || bb.remaining() < entryLen) break
            val buf = ByteArray(entryLen)
            bb.get(buf)
            val s = String(buf, StandardCharsets.UTF_8)
            val eq = s.indexOf('=')
            if (eq > 0) {
                val key = s.substring(0, eq).lowercase()
                val value = s.substring(eq + 1).trim()
                if (key !in out && value.isNotEmpty()) out[key] = value
            }
        }
    }

    private fun parseFlacPictureData(data: ByteArray, start: Int, len: Int): ByteArray? {
        if (len < 32) return null
        val bb = ByteBuffer.wrap(data, start, len).order(ByteOrder.BIG_ENDIAN)
        bb.int // picture type
        val mimeLen = bb.int
        if (mimeLen < 0 || bb.remaining() < mimeLen + 4) return null
        bb.position(bb.position() + mimeLen)
        val descLen = bb.int
        if (descLen < 0 || bb.remaining() < descLen + 20) return null
        bb.position(bb.position() + descLen + 16) // skip w, h, depth, colors
        val picLen = bb.int
        if (picLen <= 0 || bb.remaining() < picLen) return null
        val out = ByteArray(picLen)
        bb.get(out)
        return out
    }

    /** Rewrite a FLAC file with stripped ID3, clean Echo Nano Vorbis comments, and single baseline JPEG cover. */
    fun writeCleanFlac(
        file: File,
        meta: TrackMeta,
        keepAlbumArtist: Boolean = false,
        coverJpeg: Triple<ByteArray, Int, Int>? = null,
    ): Boolean {
        val (cleanBytes, strippedId3) = stripId3FromFlacBytes(file.readBytes())
        if (!isFlacMagic(cleanBytes, 0)) return strippedId3

        val keptBlocks = mutableListOf<Pair<Int, ByteArray>>()
        var pos = 4
        while (pos + 4 <= cleanBytes.size) {
            val header = cleanBytes[pos].toInt() and 0xFF
            val isLast = (header and 0x80) != 0
            val blockType = header and 0x7F
            val len = ((cleanBytes[pos + 1].toInt() and 0xFF) shl 16) or
                ((cleanBytes[pos + 2].toInt() and 0xFF) shl 8) or
                (cleanBytes[pos + 3].toInt() and 0xFF)
            pos += 4
            if (pos + len > cleanBytes.size) break
            // Keep STREAMINFO (0) and SEEKTABLE (3); drop old VORBIS_COMMENT (4), PICTURE (6), PADDING (1)
            if (blockType == 0 || blockType == 3) {
                keptBlocks += blockType to cleanBytes.copyOfRange(pos, pos + len)
            }
            pos += len
            if (isLast) break
        }
        val audioFramesStart = pos

        // Build clean VORBIS_COMMENT block (type 4)
        val commentList = mutableListOf(
            "TITLE=${meta.title}",
            "ARTIST=${meta.artist}",
            "ALBUM=${meta.album}",
            "TRACKNUMBER=${meta.trackNumber}",
        )
        if (meta.year.isNotBlank()) commentList += "DATE=${meta.year.take(4)}"
        if (meta.genre.isNotBlank()) commentList += "GENRE=${meta.genre}"
        if (keepAlbumArtist && meta.albumArtist.isNotBlank()) commentList += "ALBUMARTIST=${meta.albumArtist}"
        keptBlocks += 4 to buildVorbisCommentPayload(commentList)

        // Build clean PICTURE block (type 6) if cover art provided
        if (coverJpeg != null) {
            keptBlocks += 6 to buildFlacPicturePayload(coverJpeg.first, coverJpeg.second, coverJpeg.third)
        }

        val out = ByteArrayOutputStream(cleanBytes.size + 4096)
        out.write("fLaC".toByteArray(StandardCharsets.US_ASCII))
        for ((idx, block) in keptBlocks.withIndex()) {
            val isLast = idx == keptBlocks.lastIndex
            val blockType = block.first
            val payload = block.second
            val b0 = (if (isLast) 0x80 else 0x00) or (blockType and 0x7F)
            out.write(b0)
            out.write((payload.size ushr 16) and 0xFF)
            out.write((payload.size ushr 8) and 0xFF)
            out.write(payload.size and 0xFF)
            out.write(payload)
        }
        out.write(cleanBytes, audioFramesStart, cleanBytes.size - audioFramesStart)

        val tmp = File(file.parentFile, "${file.name}.clean")
        tmp.writeBytes(out.toByteArray())
        tmp.renameTo(file)
        return strippedId3
    }

    private fun buildVorbisCommentPayload(entries: List<String>): ByteArray {
        val vendor = "EchoDrop".toByteArray(StandardCharsets.UTF_8)
        val encoded = entries.map { it.toByteArray(StandardCharsets.UTF_8) }
        val totalSize = 4 + vendor.size + 4 + encoded.sumOf { 4 + it.size }
        val bb = ByteBuffer.allocate(totalSize).order(ByteOrder.LITTLE_ENDIAN)
        bb.putInt(vendor.size)
        bb.put(vendor)
        bb.putInt(encoded.size)
        for (e in encoded) {
            bb.putInt(e.size)
            bb.put(e)
        }
        return bb.array()
    }

    private fun buildFlacPicturePayload(jpeg: ByteArray, width: Int, height: Int): ByteArray {
        val mime = "image/jpeg".toByteArray(StandardCharsets.US_ASCII)
        val desc = "Cover".toByteArray(StandardCharsets.UTF_8)
        val totalSize = 4 + 4 + mime.size + 4 + desc.size + 16 + 4 + jpeg.size
        val bb = ByteBuffer.allocate(totalSize).order(ByteOrder.BIG_ENDIAN)
        bb.putInt(3) // Front Cover
        bb.putInt(mime.size)
        bb.put(mime)
        bb.putInt(desc.size)
        bb.put(desc)
        bb.putInt(width)
        bb.putInt(height)
        bb.putInt(24)
        bb.putInt(0)
        bb.putInt(jpeg.size)
        bb.put(jpeg)
        return bb.array()
    }

    /** Rewrite an MP3 file with a clean ID3v2.3 header (strips ID3v2.4/ID3v1/bloat). */
    fun writeCleanMp3Id3v23(
        file: File,
        meta: TrackMeta,
        keepAlbumArtist: Boolean = false,
        coverJpeg: ByteArray? = null,
    ) {
        val raw = file.readBytes()
        var audioStart = 0
        if (raw.size >= 10 && raw[0] == 'I'.code.toByte() && raw[1] == 'D'.code.toByte() && raw[2] == '3'.code.toByte()) {
            val flags = raw[5].toInt() and 0xFF
            val size = ((raw[6].toInt() and 0x7F) shl 21) or
                ((raw[7].toInt() and 0x7F) shl 14) or
                ((raw[8].toInt() and 0x7F) shl 7) or
                (raw[9].toInt() and 0x7F)
            audioStart = (10 + size + if ((flags and 0x10) != 0) 10 else 0).coerceAtMost(raw.size)
        }
        var audioEnd = raw.size
        if (audioEnd - audioStart > 128) {
            val t = audioEnd - 128
            if (raw[t] == 'T'.code.toByte() && raw[t + 1] == 'A'.code.toByte() && raw[t + 2] == 'G'.code.toByte()) {
                audioEnd = t
            }
        }

        val frames = ByteArrayOutputStream()
        fun addTextFrame(id: String, value: String) {
            if (value.isBlank()) return
            // Encoding 1 = UTF-16 with BOM (universal ID3v2.3 compatibility)
            val textBytes = value.toByteArray(Charsets.UTF_16)
            val bodyLen = 1 + textBytes.size
            frames.write(id.toByteArray(StandardCharsets.US_ASCII))
            frames.write((bodyLen ushr 24) and 0xFF)
            frames.write((bodyLen ushr 16) and 0xFF)
            frames.write((bodyLen ushr 8) and 0xFF)
            frames.write(bodyLen and 0xFF)
            frames.write(0)
            frames.write(0)
            frames.write(1)
            frames.write(textBytes)
        }

        addTextFrame("TIT2", meta.title)
        addTextFrame("TPE1", meta.artist)
        addTextFrame("TALB", meta.album)
        addTextFrame("TRCK", meta.trackNumber.toString())
        if (meta.year.isNotBlank()) addTextFrame("TYER", meta.year.take(4))
        if (meta.genre.isNotBlank()) addTextFrame("TCON", meta.genre)
        if (keepAlbumArtist && meta.albumArtist.isNotBlank()) addTextFrame("TPE2", meta.albumArtist)

        if (coverJpeg != null) {
            val apicBody = ByteArrayOutputStream()
            apicBody.write(0) // ISO-8859-1 description
            apicBody.write("image/jpeg".toByteArray(StandardCharsets.US_ASCII))
            apicBody.write(0)
            apicBody.write(3) // Front cover
            apicBody.write(0) // Empty description terminator
            apicBody.write(coverJpeg)
            val b = apicBody.toByteArray()
            frames.write("APIC".toByteArray(StandardCharsets.US_ASCII))
            frames.write((b.size ushr 24) and 0xFF)
            frames.write((b.size ushr 16) and 0xFF)
            frames.write((b.size ushr 8) and 0xFF)
            frames.write(b.size and 0xFF)
            frames.write(0)
            frames.write(0)
            frames.write(b)
        }

        val frameBytes = frames.toByteArray()
        val tagSize = frameBytes.size
        val out = ByteArrayOutputStream(10 + tagSize + (audioEnd - audioStart))
        out.write("ID3".toByteArray(StandardCharsets.US_ASCII))
        out.write(3) // ID3v2.3
        out.write(0)
        out.write(0)
        out.write((tagSize ushr 21) and 0x7F)
        out.write((tagSize ushr 14) and 0x7F)
        out.write((tagSize ushr 7) and 0x7F)
        out.write(tagSize and 0x7F)
        out.write(frameBytes)
        out.write(raw, audioStart, audioEnd - audioStart)

        val tmp = File(file.parentFile, "${file.name}.clean")
        tmp.writeBytes(out.toByteArray())
        tmp.renameTo(file)
    }
}
