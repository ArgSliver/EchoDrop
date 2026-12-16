package io.github.argsliver.echodrop.core

import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.math.abs

/**
 * Structured MusicBrainz WS/2 Lucene + Cover Art Archive client with artist/tracklist verification.
 * Mirrors the verified v0.1.3 Linux desktop algorithm.
 */
class MusicBrainzClient(
    private val userAgent: String = "EchoDropAndroid/0.1.6 (https://github.com/ArgSliver/EchoDrop)",
) {
    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var lastReqMs = 0L

    private val albumPrefixRe = Regex("^(?:Album|EP|Single)\\s*[-–—:]\\s*", RegexOption.IGNORE_CASE)
    private val luceneSpecialRe = Regex("""([+\-&|!(){}\[\]^"~*?:\\/])""")
    private val nonAlnumRe = Regex("[^a-z0-9]+")

    fun cleanAlbumGuess(raw: String): String =
        albumPrefixRe.replace(raw.trim(), "").trim().ifBlank { raw.trim() }

    private fun escapeLucene(text: String): String =
        luceneSpecialRe.replace(text.trim()) { "\\${it.value}" }

    private fun norm(text: String): String = nonAlnumRe.replace(text.lowercase(), " ").trim()

    fun textSimilarity(a: String, b: String): Double {
        val na = norm(a)
        val nb = norm(b)
        if (na.isEmpty() || nb.isEmpty()) return 0.0
        if (na == nb) return 1.0
        val ta = na.split(" ").toSet()
        val tb = nb.split(" ").toSet()
        val inter = ta.intersect(tb).size.toDouble()
        val union = ta.union(tb).size.toDouble()
        return if (union > 0) inter / union else 0.0
    }

    private fun rateLimit() {
        val elapsed = System.currentTimeMillis() - lastReqMs
        if (elapsed < 1250L) {
            Thread.sleep(1250L - elapsed)
        }
        lastReqMs = System.currentTimeMillis()
    }

    private fun mbGet(endpoint: String, params: Map<String, String>): JSONObject? {
        val urlBuilder = "https://musicbrainz.org/ws/2/${endpoint.trimStart('/')}".toHttpUrl().newBuilder()
        for ((k, v) in params) urlBuilder.addQueryParameter(k, v)
        urlBuilder.addQueryParameter("fmt", "json")
        val req = Request.Builder()
            .url(urlBuilder.build())
            .header("User-Agent", userAgent)
            .header("Accept", "application/json")
            .build()

        for (attempt in 0 until 3) {
            rateLimit()
            try {
                client.newCall(req).execute().use { resp ->
                    if (resp.code in setOf(429, 503) && attempt < 2) {
                        Thread.sleep(1500L * (attempt + 1))
                        return@use
                    }
                    if (!resp.isSuccessful) return null
                    val body = resp.body?.string() ?: return null
                    return JSONObject(body)
                }
            } catch (_: Exception) {
                if (attempt < 2) Thread.sleep(1500L * (attempt + 1))
            }
        }
        return null
    }

    fun fetchCoverArt(releaseMbid: String): ByteArray? {
        if (releaseMbid.isBlank()) return null
        for (suffix in listOf("front-500", "front")) {
            val req = Request.Builder()
                .url("https://coverartarchive.org/release/$releaseMbid/$suffix")
                .header("User-Agent", userAgent)
                .build()
            try {
                client.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val bytes = resp.body?.bytes()
                        if (bytes != null && bytes.isNotEmpty()) return bytes
                    }
                }
            } catch (_: Exception) {
            }
        }
        return null
    }

    fun extractArtistCredit(obj: JSONObject): String {
        val arr = obj.optJSONArray("artist-credit") ?: return ""
        val sb = StringBuilder()
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val name = item.optString("name").ifBlank { item.optJSONObject("artist")?.optString("name").orEmpty() }
            sb.append(name).append(item.optString("joinphrase"))
        }
        return sb.toString().trim()
    }

    private fun extractGenre(rel: JSONObject): String {
        val sources = listOf(
            rel.optJSONArray("genres"),
            rel.optJSONArray("tags"),
            rel.optJSONObject("release-group")?.optJSONArray("genres"),
            rel.optJSONObject("release-group")?.optJSONArray("tags"),
        )
        for (arr in sources) {
            if (arr != null && arr.length() > 0) {
                var bestName = ""
                var bestCount = -1
                for (i in 0 until arr.length()) {
                    val g = arr.optJSONObject(i) ?: continue
                    val c = g.optInt("count", 0)
                    val n = g.optString("name").trim()
                    if (n.isNotEmpty() && c > bestCount) {
                        bestCount = c
                        bestName = n
                    }
                }
                if (bestName.isNotEmpty()) {
                    return bestName.replaceFirstChar { it.uppercase() }
                }
            }
        }
        return ""
    }

    private fun scoreCandidate(rel: JSONObject, trackCount: Int, artistHint: String, albumHint: String): Double {
        var score = rel.optDouble("score", 0.0)
        when (rel.optString("status")) {
            "Official" -> score += 12.0
            "Bootleg" -> score -= 15.0
        }
        val relTracks = rel.optInt("track-count", 0)
        if (trackCount > 1 && relTracks == trackCount) score += 25.0
        else if (trackCount > 1 && relTracks > 0) score -= minOf(30.0, abs(relTracks - trackCount) * 3.0)

        val relTitle = rel.optString("title")
        val relArtist = extractArtistCredit(rel)
        if (artistHint.isNotBlank()) {
            val aSim = textSimilarity(artistHint, relArtist)
            score += when {
                aSim >= 0.8 -> 45.0
                aSim >= 0.5 -> 15.0
                else -> -65.0
            }
        }
        if (albumHint.isNotBlank()) {
            val tSim = textSimilarity(albumHint, relTitle)
            score += when {
                tSim >= 0.85 -> 45.0
                tSim >= 0.55 -> 15.0
                else -> -40.0
            }
            if (artistHint.isNotBlank() && textSimilarity(artistHint, relTitle) >= 0.85 && textSimilarity(artistHint, albumHint) < 0.7) {
                score -= 55.0
            }
        }
        if (rel.optString("date").isNotBlank()) score += 3.0
        return score
    }

    private fun verifyMatch(full: JSONObject, artistHint: String, albumHint: String, localTitles: List<String>): Boolean {
        val relArtist = extractArtistCredit(full)
        val relAlbum = full.optString("title")
        val aSim = if (artistHint.isNotBlank()) textSimilarity(artistHint, relArtist) else 0.6
        val tSim = if (albumHint.isNotBlank()) textSimilarity(albumHint, relAlbum) else 0.6
        if (artistHint.isNotBlank() && aSim < 0.45) return false

        val mbTracks = mutableListOf<String>()
        val media = full.optJSONArray("media") ?: JSONArray()
        for (i in 0 until media.length()) {
            val tracks = media.optJSONObject(i)?.optJSONArray("tracks") ?: continue
            for (j in 0 until tracks.length()) {
                val tr = tracks.optJSONObject(j) ?: continue
                val title = tr.optString("title").ifBlank { tr.optJSONObject("recording")?.optString("title").orEmpty() }
                if (title.isNotBlank()) mbTracks += title
            }
        }
        if (mbTracks.isNotEmpty() && localTitles.size > 1) {
            val matched = localTitles.count { lt -> mbTracks.maxOfOrNull { mt -> textSimilarity(lt, mt) }?.let { it >= 0.5 } == true }
            if (matched.toDouble() / localTitles.size >= 0.35) return true
            return aSim >= 0.75 && tSim >= 0.75
        }
        return !(albumHint.isNotBlank() && tSim < 0.45 && aSim < 0.75)
    }

    data class ReleaseMatch(
        val mbid: String,
        val album: String,
        val artist: String,
        val year: String,
        val genre: String,
        val tracks: List<Pair<Int, String>>,
        val coverBytes: ByteArray?,
    )

    fun lookupRelease(
        artistHint: String,
        albumHint: String,
        localTitles: List<String>,
        trackCount: Int,
        fetchCover: Boolean,
    ): ReleaseMatch? {
        val queries = mutableListOf<String>()
        if (albumHint.isNotBlank() && artistHint.isNotBlank()) {
            queries += """release:"${escapeLucene(albumHint)}" AND artist:"${escapeLucene(artistHint)}""""
        }
        if (albumHint.isNotBlank() && trackCount > 1) {
            queries += """release:"${escapeLucene(albumHint)}" AND tracks:$trackCount"""
        }
        val rawFallback = listOf(artistHint, albumHint).filter { it.isNotBlank() }.joinToString(" ")
        if (rawFallback.isNotBlank()) queries += rawFallback

        val seen = mutableSetOf<String>()
        val candidates = mutableListOf<JSONObject>()
        for (q in queries) {
            val data = mbGet("release", mapOf("query" to q, "limit" to "8")) ?: continue
            val arr = data.optJSONArray("releases") ?: continue
            for (i in 0 until arr.length()) {
                val rel = arr.optJSONObject(i) ?: continue
                val id = rel.optString("id")
                if (id.isNotBlank() && seen.add(id)) candidates += rel
            }
            if (candidates.any { scoreCandidate(it, trackCount, artistHint, albumHint) >= 150.0 }) break
        }

        val ranked = candidates.sortedByDescending { scoreCandidate(it, trackCount, artistHint, albumHint) }
        for (cand in ranked.take(3)) {
            val id = cand.optString("id")
            if (id.isBlank()) continue
            val full = mbGet("release/$id", mapOf("inc" to "recordings artist-credits release-groups genres tags")) ?: cand
            if (!verifyMatch(full, artistHint, albumHint, localTitles)) continue
            val tracks = mutableListOf<Pair<Int, String>>()
            val media = full.optJSONArray("media") ?: JSONArray()
            for (i in 0 until media.length()) {
                val arr = media.optJSONObject(i)?.optJSONArray("tracks") ?: continue
                for (j in 0 until arr.length()) {
                    val tr = arr.optJSONObject(j) ?: continue
                    val pos = tr.optInt("position", tracks.size + 1)
                    val title = tr.optString("title").ifBlank { tr.optJSONObject("recording")?.optString("title").orEmpty() }
                    tracks += pos to title
                }
            }
            val cover = if (fetchCover) fetchCoverArt(id) else null
            return ReleaseMatch(
                mbid = id,
                album = full.optString("title"),
                artist = extractArtistCredit(full),
                year = full.optString("date").take(4),
                genre = extractGenre(full),
                tracks = tracks,
                coverBytes = cover,
            )
        }
        return null
    }
}
