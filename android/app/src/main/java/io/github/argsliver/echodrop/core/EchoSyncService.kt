package io.github.argsliver.echodrop.core

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import io.github.argsliver.echodrop.EchoDropApp
import io.github.argsliver.echodrop.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch

/**
 * Battery-friendly Foreground Service that keeps active EchoDrop downloads/syncs running
 * even if the user closes/swipes away the UI, showing a silent progress notification with
 * the current track/step and a finish notification on completion — then stops itself immediately.
 */
class EchoSyncService : Service() {

    companion object {
        const val CHANNEL_PROGRESS = "echodrop_sync_progress"
        const val CHANNEL_DONE = "echodrop_sync_done"
        const val NOTIF_ID_PROGRESS = 1001
        const val NOTIF_ID_DONE = 1002
        const val ACTION_START = "io.github.argsliver.echodrop.action.START_SYNC_SERVICE"
        const val ACTION_CANCEL = "io.github.argsliver.echodrop.action.CANCEL_SYNC"

        fun ensureChannels(context: Context) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

            val progressChannel = NotificationChannel(
                CHANNEL_PROGRESS,
                "Sync Progress (Silent)",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Silent ongoing progress while EchoDrop downloads, tags, and exports music."
                setSound(null, null)
                enableVibration(false)
                setShowBadge(false)
            }

            val doneChannel = NotificationChannel(
                CHANNEL_DONE,
                "Sync Completed",
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply {
                description = "Notifies when an EchoDrop album/song sync finishes or fails."
            }

            nm.createNotificationChannel(progressChannel)
            nm.createNotificationChannel(doneChannel)
        }

        fun start(context: Context) {
            ensureChannels(context)
            val intent = Intent(context, EchoSyncService::class.java).setAction(ACTION_START)
            runCatching {
                ContextCompat.startForegroundService(context, intent)
            }
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var collectorJob: Job? = null
    private var lastUpdateMs = 0L
    private var sawBusy = false
    private var lastProgressTitle = ""
    private var lastProgressPct = -1

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ensureChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val app = application as EchoDropApp
        val coordinator = app.coordinator

        if (intent?.action == ACTION_CANCEL) {
            coordinator.cancelActive()
            stopSelfCleanly()
            return START_NOT_STICKY
        }

        val current = coordinator.state.value
        val fgType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else {
            0
        }
        ServiceCompat.startForeground(
            this,
            NOTIF_ID_PROGRESS,
            buildProgressNotification(current.stageLabel, current.progress),
            fgType,
        )

        if (!current.busy) {
            stopSelfCleanly()
            return START_NOT_STICKY
        }

        sawBusy = true
        if (collectorJob == null) {
            collectorJob = scope.launch {
                coordinator.state.collectLatest { st ->
                    if (st.busy) {
                        sawBusy = true
                        val now = System.currentTimeMillis()
                        val pct = (st.progress * 100f).toInt().coerceIn(0, 100)
                        val changed = st.stageLabel != lastProgressTitle || pct != lastProgressPct
                        if (changed && (now - lastUpdateMs >= 350L || pct >= 100 || lastUpdateMs == 0L)) {
                            lastUpdateMs = now
                            lastProgressTitle = st.stageLabel
                            lastProgressPct = pct
                            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                            nm.notify(NOTIF_ID_PROGRESS, buildProgressNotification(st.stageLabel, st.progress))
                        }
                    } else if (sawBusy) {
                        sawBusy = false
                        postCompletionNotification(st.lastOutcome, st.stageLabel)
                        stopSelfCleanly()
                    }
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        val app = application as EchoDropApp
        val st = app.coordinator.state.value
        if (!st.busy || !st.settings.backgroundSyncEnabled) {
            app.coordinator.cancelActive()
            stopSelfCleanly()
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        val app = application as EchoDropApp
        app.coordinator.cancelActive()
        postCompletionNotification(SyncOutcome.FAILED, "Background sync timed out by Android.")
        stopSelfCleanly()
    }

    override fun onDestroy() {
        collectorJob?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    private fun stopSelfCleanly() {
        collectorJob?.cancel()
        collectorJob = null
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun openAppPendingIntent(): PendingIntent {
        val openIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        return PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun cancelPendingIntent(): PendingIntent {
        val cancelIntent = Intent(this, EchoSyncService::class.java).setAction(ACTION_CANCEL)
        return PendingIntent.getService(
            this,
            1,
            cancelIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun buildProgressNotification(stageText: String, progress: Float): Notification {
        val pct = (progress * 100f).toInt().coerceIn(0, 100)
        val indeterminate = pct <= 2
        val cleanText = stageText.ifBlank { "Working..." }
        return NotificationCompat.Builder(this, CHANNEL_PROGRESS)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle("EchoDrop syncing ($pct%)")
            .setContentText(cleanText)
            .setStyle(NotificationCompat.BigTextStyle().bigText(cleanText))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setProgress(100, pct, indeterminate)
            .setContentIntent(openAppPendingIntent())
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Cancel", cancelPendingIntent())
            .build()
    }

    private fun postCompletionNotification(outcome: SyncOutcome, summary: String) {
        if (outcome == SyncOutcome.CANCELLED || outcome == SyncOutcome.NONE) return
        val isSuccess = outcome == SyncOutcome.SUCCESS
        val title = if (isSuccess) "EchoDrop Sync Complete" else "EchoDrop Sync Failed"
        val icon = if (isSuccess) android.R.drawable.stat_sys_download_done else android.R.drawable.stat_notify_error
        val notif = NotificationCompat.Builder(this, CHANNEL_DONE)
            .setSmallIcon(icon)
            .setContentTitle(title)
            .setContentText(summary)
            .setStyle(NotificationCompat.BigTextStyle().bigText(summary))
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(openAppPendingIntent())
            .build()
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIF_ID_DONE, notif)
    }
}
