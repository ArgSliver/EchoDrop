package io.github.argsliver.echodrop

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.core.content.ContextCompat
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import io.github.argsliver.echodrop.core.SourceMode
import io.github.argsliver.echodrop.ui.EchoDropViewModel

class MainActivity : ComponentActivity() {
    private val vm: EchoDropViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleShareIntent(intent)

        setContent {
            val context = LocalContext.current
            val colorScheme = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                dynamicDarkColorScheme(context)
            } else {
                darkColorScheme()
            }
            MaterialTheme(colorScheme = colorScheme) {
                EchoDropScreen(vm)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleShareIntent(intent)
    }

    private fun handleShareIntent(intent: Intent?) {
        if (intent?.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            intent.getStringExtra(Intent.EXTRA_TEXT)?.let { vm.onSharedText(it) }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun EchoDropScreen(vm: EchoDropViewModel) {
    val state by vm.state.collectAsState()
    var selectedTab by remember { mutableIntStateOf(0) }
    val context = LocalContext.current
    val activity = context as? Activity

    val notifPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { /* Service & notifications run cleanly whether granted or denied */ }

    val requestNotifPermissionIfNeeded: (Boolean) -> Unit = { force ->
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            (force || state.settings.backgroundSyncEnabled) &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    val ensureNotificationPermission: () -> Unit = { requestNotifPermissionIfNeeded(false) }

    // Only keep screen awake if background mode is OFF; when ON, let user lock screen to save battery
    val keepScreenAwake = state.busy && !state.settings.backgroundSyncEnabled
    DisposableEffect(keepScreenAwake) {
        if (keepScreenAwake) {
            activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
        onDispose {
            activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    val exportPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) vm.setExportTreeUri(uri)
    }
    val localFolderPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) {
            ensureNotificationPermission()
            selectedTab = 0
            vm.sanitizeLocalFolder(uri)
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("EchoDrop v${BuildConfig.VERSION_NAME}") },
                actions = {
                    IconButton(onClick = { vm.refreshHealth() }) {
                        Icon(Icons.Default.Refresh, contentDescription = "Check backend")
                    }
                },
            )
        },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = selectedTab == 0,
                    onClick = { selectedTab = 0 },
                    icon = { Icon(Icons.Default.Download, contentDescription = null) },
                    label = { Text("Grab & Sync") },
                )
                NavigationBarItem(
                    selected = selectedTab == 1,
                    onClick = { selectedTab = 1 },
                    icon = { Icon(Icons.Default.Folder, contentDescription = null) },
                    label = { Text("Local Folder") },
                )
                NavigationBarItem(
                    selected = selectedTab == 2,
                    onClick = { selectedTab = 2 },
                    icon = { Icon(Icons.Default.Settings, contentDescription = null) },
                    label = { Text("Settings") },
                )
            }
        },
    ) { padding ->
        when (selectedTab) {
            0 -> GrabTab(
                vm = vm,
                modifier = Modifier.padding(padding),
                onPickExportFolder = { exportPicker.launch(null) },
                onEnsureNotifPermission = ensureNotificationPermission,
            )
            1 -> LocalTab(
                busy = state.busy,
                exportLabel = state.settings.exportTreeLabel,
                modifier = Modifier.padding(padding),
                onPickSourceFolder = { localFolderPicker.launch(null) },
                onPickExportFolder = { exportPicker.launch(null) },
            )
            else -> SettingsTab(
                vm = vm,
                modifier = Modifier.padding(padding),
                onPickExportFolder = { exportPicker.launch(null) },
                onEnsureNotifPermission = { requestNotifPermissionIfNeeded(true) },
            )
        }
    }
}

@Composable
private fun GrabTab(
    vm: EchoDropViewModel,
    modifier: Modifier,
    onPickExportFolder: () -> Unit,
    onEnsureNotifPermission: () -> Unit,
) {
    val state by vm.state.collectAsState()
    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Source mode toggle chips
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SourceMode.entries.forEach { mode ->
                FilterChip(
                    selected = state.settings.sourceMode == mode,
                    onClick = { vm.updateSettings { it.copy(sourceMode = mode) } },
                    label = { Text(if (mode == SourceMode.PARABOLIC_YTDLP) "Parabolic / yt-dlp" else "slskd Server") },
                )
            }
        }
        Text(state.healthText, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

        OutlinedTextField(
            value = state.query,
            onValueChange = vm::onQueryChanged,
            modifier = Modifier.fillMaxWidth(),
            label = { Text("Album, song, or YouTube Music / Bandcamp URL") },
            singleLine = true,
        )

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            OutlinedButton(
                onClick = { vm.search(autoGrabFirst = false) },
                enabled = !state.busy && state.query.isNotBlank(),
                modifier = Modifier.weight(1f),
            ) {
                Text("Search")
            }
            Button(
                onClick = {
                    onEnsureNotifPermission()
                    vm.search(autoGrabFirst = true)
                },
                enabled = !state.busy && state.query.isNotBlank(),
                modifier = Modifier.weight(1.4f),
            ) {
                Text("Auto Grab & Echo Sync")
            }
        }

        // Export target card (tap to pick USB-C Snowsky Echo Nano or SD card)
        OutlinedCard(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(onClick = onPickExportFolder),
        ) {
            Row(
                modifier = Modifier.padding(12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Export To (Tap to Pick USB-C Echo Nano)", style = MaterialTheme.typography.labelMedium)
                    Text(state.settings.exportTreeLabel, fontWeight = FontWeight.Medium)
                }
                Icon(Icons.Default.Usb, contentDescription = "Choose folder")
            }
        }

        // Progress + cancel
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(state.stageLabel, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            if (state.busy) {
                TextButton(onClick = { vm.cancelActive() }) { Text("Cancel") }
            }
        }
        LinearProgressIndicator(progress = { state.progress }, modifier = Modifier.fillMaxWidth())

        // Results list
        if (state.candidates.isNotEmpty()) {
            Text("Search Results", style = MaterialTheme.typography.titleSmall)
            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                items(state.candidates, key = { it.id }) { cand ->
                    ElevatedCard(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable(enabled = !state.busy) {
                                onEnsureNotifPermission()
                                vm.grabCandidate(cand)
                            },
                    ) {
                        Column(modifier = Modifier.padding(12.dp)) {
                            Text(cand.title, fontWeight = FontWeight.SemiBold)
                            if (cand.subtitle.isNotBlank()) {
                                Text(cand.subtitle, style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }
                }
            }
        } else {
            // Activity log
            Text("Activity Log", style = MaterialTheme.typography.titleSmall)
            Surface(
                tonalElevation = 2.dp,
                shape = MaterialTheme.shapes.medium,
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
            ) {
                LazyColumn(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    items(state.logs) { line ->
                        Text(line, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
                    }
                }
            }
        }
    }
}

@Composable
private fun LocalTab(
    busy: Boolean,
    exportLabel: String,
    modifier: Modifier,
    onPickSourceFolder: () -> Unit,
    onPickExportFolder: () -> Unit,
) {
    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text("Local Album Sanitizer", style = MaterialTheme.typography.titleLarge)
        Text(
            "Pick any downloaded album folder on your phone or SD card. EchoDrop will look it up on MusicBrainz, " +
                "strip ID3-on-FLAC headers & tag bloat, resize cover art to 500×500 baseline JPEG, and export in track order.",
            style = MaterialTheme.typography.bodyMedium,
        )
        Button(
            onClick = onPickSourceFolder,
            enabled = !busy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Default.FolderOpen, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("Choose Album Folder to Echo Sync")
        }
        OutlinedButton(onClick = onPickExportFolder, modifier = Modifier.fillMaxWidth()) {
            Text("Export Destination: $exportLabel")
        }
    }
}

@Composable
private fun SettingsTab(
    vm: EchoDropViewModel,
    modifier: Modifier,
    onPickExportFolder: () -> Unit,
    onEnsureNotifPermission: () -> Unit,
) {
    val state by vm.state.collectAsState()
    val s = state.settings
    var slskdUrl by remember(s.slskdUrl) { mutableStateOf(s.slskdUrl) }
    var slskdKey by remember(s.slskdApiKey) { mutableStateOf(s.slskdApiKey) }
    var template by remember(s.folderTemplate) { mutableStateOf(s.folderTemplate) }

    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Background Sync & Notifications", style = MaterialTheme.typography.titleMedium)
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.weight(1f).padding(end = 8.dp)) {
                Text("Run Active Jobs in Background")
                Text(
                    "Keep downloading/syncing after closing the app with a silent progress notification and a finish alert. Stops completely when idle to save battery.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Switch(
                checked = s.backgroundSyncEnabled,
                onCheckedChange = { enabled ->
                    vm.updateSettings { it.copy(backgroundSyncEnabled = enabled) }
                    if (enabled) onEnsureNotifPermission()
                },
            )
        }

        HorizontalDivider()
        Text("Parabolic / yt-dlp", style = MaterialTheme.typography.titleMedium)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf("flac", "mp3", "m4a").forEach { fmt ->
                FilterChip(
                    selected = s.audioFormat == fmt,
                    onClick = { vm.updateSettings { it.copy(audioFormat = fmt) } },
                    label = { Text(fmt.uppercase()) },
                )
            }
        }
        Text(
            "Tip: MP3 or M4A is much faster & smaller for YouTube Music (which streams lossy audio).",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text("Parallel Album Track Downloads", style = MaterialTheme.typography.labelLarge)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(1, 2, 3, 4).forEach { count ->
                FilterChip(
                    selected = s.parallelDownloads == count,
                    onClick = { vm.updateSettings { it.copy(parallelDownloads = count) } },
                    label = { Text("${count}x") },
                )
            }
        }
        OutlinedButton(onClick = { vm.updateYtDlpEngine() }, enabled = !state.busy) {
            Text("Update On-Device yt-dlp Engine")
        }

        HorizontalDivider()
        Text("slskd Server (Soulseek over LAN / Tailscale)", style = MaterialTheme.typography.titleMedium)
        OutlinedTextField(
            value = slskdUrl,
            onValueChange = { slskdUrl = it },
            label = { Text("slskd URL (e.g. http://192.168.1.10:5030)") },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )
        OutlinedTextField(
            value = slskdKey,
            onValueChange = { slskdKey = it },
            label = { Text("slskd API Key") },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )
        Button(onClick = { vm.updateSettings { it.copy(slskdUrl = slskdUrl.trim(), slskdApiKey = slskdKey.trim()) } }) {
            Text("Save slskd Settings")
        }

        HorizontalDivider()
        Text("Snowsky Echo Nano Sanitizer & Export", style = MaterialTheme.typography.titleMedium)
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Text("Enable Echo Nano Sanitizer", modifier = Modifier.weight(1f))
            Switch(
                checked = s.echoSanitizeEnabled,
                onCheckedChange = { v -> vm.updateSettings { it.copy(echoSanitizeEnabled = v) } },
            )
        }
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Text("Fetch Cover Art Archive artwork", modifier = Modifier.weight(1f))
            Switch(
                checked = s.fetchCoverArt,
                onCheckedChange = { v -> vm.updateSettings { it.copy(fetchCoverArt = v) } },
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(300, 500, 650).forEach { sz ->
                FilterChip(
                    selected = s.echoCoverSize == sz,
                    onClick = { vm.updateSettings { it.copy(echoCoverSize = sz) } },
                    label = { Text("${sz}px JPG") },
                )
            }
        }
        OutlinedTextField(
            value = template,
            onValueChange = { template = it },
            label = { Text("Folder Template") },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { vm.updateSettings { it.copy(folderTemplate = template.trim()) } }) {
                Text("Save Template")
            }
            OutlinedButton(onClick = onPickExportFolder) {
                Text("Pick Export Folder")
            }
        }
    }
}
