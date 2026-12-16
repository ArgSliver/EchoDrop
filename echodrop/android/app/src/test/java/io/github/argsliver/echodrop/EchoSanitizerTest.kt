package io.github.argsliver.echodrop

import io.github.argsliver.echodrop.core.EchoNanoSanitizer
import io.github.argsliver.echodrop.core.TrackMeta
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.charset.StandardCharsets

class EchoSanitizerTest {

    @Test
    fun testSanitizeFatNameAndPlainTrackNumbers() {
        assertEquals("A_B_C______", EchoNanoSanitizer.sanitizeFatName("""A:B/C*?"<>|"""))
        assertEquals(1 to true, EchoNanoSanitizer.parsePlainTrackNumber("01/12"))
        assertEquals(7 to false, EchoNanoSanitizer.parsePlainTrackNumber("7"))
    }

    @Test
    fun testStripId3AndRewriteCleanFlac() {
        // Minimal synthetic FLAC: "fLaC" + last-block STREAMINFO (34 zero bytes) + 8 audio bytes
        val flacBody = ByteArrayOutputStream().apply {
            write("fLaC".toByteArray(StandardCharsets.US_ASCII))
            write(0x80) // isLast=1, type=0 (STREAMINFO)
            write(0)
            write(0)
            write(34)
            write(ByteArray(34))
            write(byteArrayOf(0xFF.toByte(), 0xF8.toByte(), 1, 2, 3, 4, 5, 6))
        }.toByteArray()

        // Prepend a 20-byte fake ID3v2 header
        val id3 = byteArrayOf('I'.code.toByte(), 'D'.code.toByte(), '3'.code.toByte(), 3, 0, 0, 0, 0, 0, 10) + ByteArray(10)
        val tmp = File.createTempFile("echodrop-test", ".flac")
        try {
            tmp.writeBytes(id3 + flacBody)
            assertEquals('I'.code.toByte(), tmp.readBytes()[0])

            val stripped = EchoNanoSanitizer.writeCleanFlac(
                tmp,
                TrackMeta(title = "Yikes", artist = "Kanye West", album = "ye", trackNumber = 2, year = "2018", genre = "Hip-Hop"),
                keepAlbumArtist = false,
                coverJpeg = Triple(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xD9.toByte()), 500, 500),
            )
            assertTrue(stripped)
            val clean = tmp.readBytes()
            assertEquals("fLaC", String(clean, 0, 4, StandardCharsets.US_ASCII))

            val (tags, pic) = EchoNanoSanitizer.readFlacBasicTags(tmp)
            assertEquals("Yikes", tags["title"])
            assertEquals("Kanye West", tags["artist"])
            assertEquals("ye", tags["album"])
            assertEquals("2", tags["tracknumber"])
            assertEquals("2018", tags["date"])
            assertNotNull(pic)
            assertEquals(4, pic!!.size)
        } finally {
            tmp.delete()
        }
    }

    @Test
    fun testWriteCleanMp3Id3v23() {
        val tmp = File.createTempFile("echodrop-test", ".mp3")
        try {
            tmp.writeBytes(byteArrayOf(0xFF.toByte(), 0xFB.toByte(), 0x90.toByte(), 0x00))
            EchoNanoSanitizer.writeCleanMp3Id3v23(
                tmp,
                TrackMeta(title = "Ghost Town", artist = "Kanye West", album = "ye", trackNumber = 6, year = "2018"),
            )
            val bytes = tmp.readBytes()
            assertEquals("ID3", String(bytes, 0, 3, StandardCharsets.US_ASCII))
            assertEquals(3, bytes[3].toInt()) // ID3v2.3
        } finally {
            tmp.delete()
        }
    }
}
