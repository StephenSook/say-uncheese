package app.sayuncheese.android.owner

import android.content.ClipboardManager
import android.content.ContentResolver
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts.PickVisualMedia
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalContext
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
internal fun VisitStart(model: WorkshopModel) {
    val context = LocalContext.current
    val store = remember(context) { OwnerStore(context) }
    VisitStart(model, store) {
        // A deliberate paste only. Never render the bearer or resolve clipboard URIs.
        val clip = context.getSystemService(ClipboardManager::class.java)?.primaryClip
        clip?.takeIf { it.itemCount == 1 }?.getItemAt(0)?.text?.toString()
    }
}

private enum class Step { Draw, Setup, Consent, Picking }

@Composable
internal fun VisitStart(model: WorkshopModel, store: OwnerStore, paste: () -> String?) {
    val resolver = LocalContext.current.contentResolver
    val scope = rememberCoroutineScope()
    var step by rememberSaveable { mutableStateOf(Step.Draw) }
    var stored by remember(store) { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(store) {
        stored = withContext(Dispatchers.IO) { store.read() != null }
    }

    val picker = rememberLauncherForActivityResult(PickVisualMedia()) { uri ->
        if (step != Step.Picking) return@rememberLauncherForActivityResult
        step = Step.Draw
        if (uri != null) model.startPhoto(store) {
            require(uri.scheme == ContentResolver.SCHEME_CONTENT)
            val media = requireNotNull(resolver.getType(uri))
            requireNotNull(resolver.openInputStream(uri)).use { readPhoto(media, it) }
        }
    }

    fun cancel() {
        step = Step.Draw
        failed = false
    }
    BackHandler(step == Step.Consent || step == Step.Setup) { if (!saving) cancel() }
    when {
        model.photoRefused -> Page {
            Label(Words.app.photoRefused, P.textBerry)
            Action(Words.app.drawInstead, onClick = model::drawInstead)
        }
        step == Step.Setup -> Page {
            if (failed) Label(Words.app.tokenError, P.textBerry)
            if (saving) Label(Words.loader.loading) else {
                Action(Words.app.pasteToken) {
                    saving = true
                    val text = runCatching(paste).getOrNull()
                    scope.launch {
                        val saved = withContext(Dispatchers.IO) { text != null && store.save(text) }
                        saving = false
                        failed = !saved
                        if (saved) {
                            stored = true
                            step = Step.Draw
                        }
                    }
                }
                if (stored) Action(Words.app.forgetToken, P.cardSnow) {
                    saving = true
                    scope.launch {
                        val removed = withContext(Dispatchers.IO) { store.forget() }
                        saving = false
                        failed = !removed
                        if (removed) {
                            stored = false
                            step = Step.Draw
                        }
                    }
                }
                Action(Words.app.cancel, P.cardSnow, ::cancel)
            }
        }
        step == Step.Consent -> Page {
            Label(Words.app.consent)
            Action(Words.app.choosePhoto) {
                step = Step.Picking
                picker.launch(PickVisualMediaRequest(PickVisualMedia.ImageOnly))
            }
            Action(Words.app.cancel, P.cardSnow, ::cancel)
        }
        step == Step.Picking -> Page { Label(Words.loader.loading) }
        else -> DrawScreen(
            model.busy, model.error,
            setup = if (model.drawingInstead) null else ({ step = Step.Setup }),
            usePhoto = if (stored && !model.drawingInstead) ({ step = Step.Consent }) else null,
            submit = model::start,
        )
    }
}
