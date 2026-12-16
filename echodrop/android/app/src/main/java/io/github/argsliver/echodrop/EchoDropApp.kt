package io.github.argsliver.echodrop

import android.app.Application
import android.util.Log
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL

class EchoDropApp : Application() {
    @Volatile
    var ytdlpReady: Boolean = false
        private set

    @Volatile
    var ytdlpInitError: String? = null
        private set

    override fun onCreate() {
        super.onCreate()
        Thread {
            try {
                YoutubeDL.getInstance().init(this)
                FFmpeg.getInstance().init(this)
                ytdlpReady = true
            } catch (e: Throwable) {
                Log.e("EchoDropApp", "Failed to init youtubedl-android", e)
                ytdlpInitError = e.message ?: e.javaClass.simpleName
            }
        }.start()
    }
}
