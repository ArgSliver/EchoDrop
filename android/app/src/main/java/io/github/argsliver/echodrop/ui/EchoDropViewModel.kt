package io.github.argsliver.echodrop.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import io.github.argsliver.echodrop.EchoDropApp
import io.github.argsliver.echodrop.core.EchoDropSettings
import io.github.argsliver.echodrop.core.SearchCandidate
import io.github.argsliver.echodrop.core.UiState
import kotlinx.coroutines.flow.StateFlow

/**
 * Thin ViewModel delegating to the app-scoped SyncCoordinator so closing and reopening
 * MainActivity seamlessly preserves live download/sync progress when background mode is enabled.
 */
class EchoDropViewModel(application: Application) : AndroidViewModel(application) {

    private val coordinator = (application as EchoDropApp).coordinator

    val state: StateFlow<UiState> = coordinator.state

    fun onQueryChanged(value: String) = coordinator.onQueryChanged(value)

    fun onSharedText(text: String) = coordinator.onSharedText(text)

    fun updateSettings(transform: (EchoDropSettings) -> EchoDropSettings) = coordinator.updateSettings(transform)

    fun setExportTreeUri(uri: Uri) = coordinator.setExportTreeUri(uri)

    fun refreshHealth() = coordinator.refreshHealth()

    fun updateYtDlpEngine() = coordinator.updateYtDlpEngine()

    fun cancelActive() = coordinator.cancelActive()

    fun search(autoGrabFirst: Boolean) = coordinator.search(autoGrabFirst)

    fun grabCandidate(candidate: SearchCandidate) = coordinator.grabCandidate(candidate)

    fun sanitizeLocalFolder(treeUri: Uri) = coordinator.sanitizeLocalFolder(treeUri)

    override fun onCleared() {
        super.onCleared()
        // If user turned OFF background execution, cancel active jobs when the UI is closed
        val st = coordinator.state.value
        if (st.busy && !st.settings.backgroundSyncEnabled) {
            coordinator.cancelActive()
        }
    }
}
