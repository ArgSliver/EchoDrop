package io.github.argsliver.echodrop

import android.app.Application
import android.content.Context
import android.util.Log
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import io.github.argsliver.echodrop.core.EchoSyncService
import io.github.argsliver.echodrop.core.SyncCoordinator
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.util.concurrent.TimeUnit

sealed class YtdlpInitState {
    data object Initializing : YtdlpInitState()
    data object Updating : YtdlpInitState()
    data class Ready(val version: String) : YtdlpInitState()
    data class Error(val message: String) : YtdlpInitState()
}

class EchoDropApp : Application() {
    private val _initState = MutableStateFlow<YtdlpInitState>(YtdlpInitState.Initializing)
    val initState: StateFlow<YtdlpInitState> = _initState

    private val initDone = CompletableDeferred<Unit>()

    val coordinator: SyncCoordinator by lazy { SyncCoordinator(this) }

    @Volatile
    var ytdlpReady: Boolean = false
        private set

    @Volatile
    var ytdlpInitError: String? = null
        private set

    suspend fun awaitYtdlpReady() {
        initDone.await()
    }

    override fun onCreate() {
        super.onCreate()
        EchoSyncService.ensureChannels(this)
        val prevHandler = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            runCatching {
                val crashFile = java.io.File(filesDir, "last_crash.txt")
                val text = buildString {
                    appendLine("Thread: ${thread.name}")
                    appendLine(throwable.stackTraceToString().take(3000))
                }
                crashFile.writeText(text)
            }
            prevHandler?.uncaughtException(thread, throwable)
        }
        Thread {
            try {
                _initState.value = YtdlpInitState.Initializing
                YoutubeDL.getInstance().init(this)
                FFmpeg.getInstance().init(this)

                // Auto-update bundled yt-dlp on first launch (and once every 24h) so YouTube Music
                // album/track extractors stay current without requiring manual Settings -> Update yt-dlp.
                val prefs = getSharedPreferences("echodrop_engine", Context.MODE_PRIVATE)
                val lastUpdate = prefs.getLong("last_ytdlp_update_ms", 0L)
                val stale = System.currentTimeMillis() - lastUpdate > TimeUnit.HOURS.toMillis(24)
                if (stale) {
                    _initState.value = YtdlpInitState.Updating
                    try {
                        val status = YoutubeDL.getInstance().updateYoutubeDL(
                            this,
                            YoutubeDL.UpdateChannel.STABLE,
                        )
                        if (status == YoutubeDL.UpdateStatus.DONE || status == YoutubeDL.UpdateStatus.ALREADY_UP_TO_DATE) {
                            prefs.edit().putLong("last_ytdlp_update_ms", System.currentTimeMillis()).apply()
                        }
                    } catch (ue: Throwable) {
                        // Offline or rate-limited — continue with bundled binary rather than blocking app
                        Log.w("EchoDropApp", "Background yt-dlp auto-update skipped: ${ue.message}")
                    }
                }

                val version = runCatching { YoutubeDL.getInstance().version(this) }
                    .getOrNull()
                    ?.takeIf { it.isNotBlank() }
                    ?: "ready"
                ytdlpReady = true
                _initState.value = YtdlpInitState.Ready(version)
            } catch (e: Throwable) {
                Log.e("EchoDropApp", "Failed to init youtubedl-android", e)
                val msg = e.message ?: e.javaClass.simpleName
                ytdlpInitError = msg
                _initState.value = YtdlpInitState.Error(msg)
            } finally {
                initDone.complete(Unit)
            }
        }.start()
    }
}
