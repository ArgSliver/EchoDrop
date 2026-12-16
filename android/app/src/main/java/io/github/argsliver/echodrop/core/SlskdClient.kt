package io.github.argsliver.echodrop.core

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit

/**
 * slskd REST API v0 client for Android (connects over LAN / Tailscale to your slskd server).
 */
class SlskdClient(private val settings: EchoDropSettings) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()

    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val audioExts = setOf("flac", "mp3", "m4a", "opus", "ogg", "wav", "alac")

    private val baseUrl: String get() = settings.slskdUrl.trimEnd('/')

    private fun reqBuilder(path: String): Request.Builder {
        val b = Request.Builder().url("$baseUrl$path").header("Accept", "application/json")
        if (settings.slskdApiKey.isNotBlank()) b.header("X-API-Key", settings.slskdApiKey)
        return b
    }

    fun healthCheck(): Pair<Boolean, String> {
        return try {
            client.newCall(reqBuilder("/api/v0/application").get().build()).execute().use { resp ->
                if (resp.code == 401) return false to "slskd rejected API key (HTTP 401)"
                if (!resp.isSuccessful) return false to "slskd HTTP ${resp.code}"
                val json = JSONObject(resp.body?.string() ?: "{}")
                val connected = json.optJSONObject("server")?.optBoolean("isConnected", true) ?: true
                val ver = json.optJSONObject("version")?.optString("current").orEmpty()
                if (!connected) false to "slskd running, not connected to Soulseek"
                else true to "Connected to slskd $ver".trim()
            }
        } catch (e: Exception) {
            false to "Cannot reach slskd: ${e.message}"
        }
    }

    fun search(query: String, onProgress: (Float, String) -> Unit): List<SearchCandidate> {
        val searchId = UUID.randomUUID().toString()
        val payload = JSONObject().put("id", searchId).put("searchText", query.trim()).toString()
        onProgress(0.1f, "Searching Soulseek via slskd...")

        client.newCall(reqBuilder("/api/v0/searches").post(payload.toRequestBody(jsonMedia)).build()).execute().use { resp ->
            if (!resp.isSuccessful) throw RuntimeException("slskd search failed (HTTP ${resp.code})")
        }

        val start = System.currentTimeMillis()
        try {
            while (System.currentTimeMillis() - start < 12_000L) {
                client.newCall(reqBuilder("/api/v0/searches/$searchId").get().build()).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val st = JSONObject(resp.body?.string() ?: "{}")
                        val count = st.optInt("responseCount", 0)
                        onProgress(0.5f, "Searching Soulseek ($count peer responses)...")
                        if (st.optBoolean("isComplete", false)) return@use
                    }
                }
                Thread.sleep(1000)
            }

            val responses = client.newCall(reqBuilder("/api/v0/searches/$searchId/responses").get().build()).execute().use { resp ->
                if (!resp.isSuccessful) JSONArray() else JSONArray(resp.body?.string() ?: "[]")
            }
            return rankResponses(responses, query)
        } finally {
            runCatching {
                client.newCall(reqBuilder("/api/v0/searches/$searchId").delete().build()).execute().close()
            }
        }
    }

    fun enqueueDownload(candidate: SearchCandidate): String {
        val user = URLEncoder.encode(candidate.peerUsername, "UTF-8")
        val arr = JSONArray()
        for ((fname, size) in candidate.remoteFiles) {
            arr.put(JSONObject().put("filename", fname).put("size", size))
        }
        client.newCall(reqBuilder("/api/v0/transfers/downloads/$user").post(arr.toString().toRequestBody(jsonMedia)).build()).execute().use { resp ->
            if (!resp.isSuccessful) throw RuntimeException("slskd enqueue failed (HTTP ${resp.code})")
        }
        return "Queued ${candidate.remoteFiles.size} file(s) from @${candidate.peerUsername} on your slskd server."
    }

    private fun rankResponses(responses: JSONArray, query: String): List<SearchCandidate> {
        val tokens = query.lowercase().split(" ").filter { it.length > 1 }
        val results = mutableListOf<SearchCandidate>()

        for (i in 0 until responses.length()) {
            val r = responses.optJSONObject(i) ?: continue
            val user = r.optString("username")
            if (user.isBlank()) continue
            val freeSlot = r.optBoolean("hasFreeUploadSlot", false)
            val queueLen = r.optInt("queueLength", 0)
            if (queueLen > 100 && !freeSlot) continue

            val filesArr = r.optJSONArray("files") ?: continue
            val byDir = mutableMapOf<String, MutableList<Pair<String, Long>>>()
            for (j in 0 until filesArr.length()) {
                val f = filesArr.optJSONObject(j) ?: continue
                val fname = f.optString("filename")
                val ext = fname.substringAfterLast('.', "").lowercase()
                if (ext !in audioExts) continue
                val dir = fname.replace('/', '\\').substringBeforeLast('\\', "")
                byDir.getOrPut(dir) { mutableListOf() } += fname to f.optLong("size", 0L)
            }

            for ((dir, dirFiles) in byDir) {
                val folderName = dir.replace('/', '\\').substringAfterLast('\\', dir).ifBlank { "Track" }
                val primaryFmt = dirFiles.first().first.substringAfterLast('.', "").lowercase()
                val totalSize = dirFiles.sumOf { it.second }
                var score = when (primaryFmt) {
                    "flac", "alac", "wav" -> if (settings.slskdPreferLossless) 100.0 else 75.0
                    "mp3" -> 65.0
                    else -> 50.0
                }
                score += if (freeSlot) 25.0 else maxOf(0.0, 15.0 - queueLen * 0.3)
                val matched = tokens.count { it in dir.lowercase() }
                score += (matched.toDouble() / maxOf(1, tokens.size)) * 30.0
                if (dirFiles.size > 1) score += minOf(15.0, dirFiles.size * 1.5)

                results += SearchCandidate(
                    id = "slskd-$user-${dir.hashCode()}",
                    source = SourceMode.SLSKD,
                    title = folderName,
                    album = folderName,
                    format = primaryFmt,
                    fileCount = dirFiles.size,
                    totalSizeBytes = totalSize,
                    peerUsername = user,
                    hasFreeSlot = freeSlot,
                    queueLength = queueLen,
                    score = score,
                    remoteFiles = dirFiles.sortedBy { it.first },
                )
            }
        }
        return results.sortedByDescending { it.score }.take(30)
    }
}
