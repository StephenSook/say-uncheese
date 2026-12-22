package app.sayuncheese.android.ui

object Words {
    object app {
        const val unavailable = "Card unavailable"
        const val title = "Say Uncheese"
        const val receipt = Words.receipt.open
        const val make = "Make cards"
        const val doodle = "Use a doodle"
        const val pasteToken = "Owner key"
        const val forgetToken = "Remove key"
        const val tokenError = "Could not save the key."
        const val usePhoto = "Use my photo"
        const val consent = "Send my photo to make cards?"
        const val choosePhoto = "Yes, choose a photo"
        const val cancel = "Cancel"
        const val photoRefused = "The workshop refused this photo."
        const val drawInstead = "Draw instead"
        const val photoError = "Choose a JPEG or PNG up to 8 MiB."
        const val ownerError = "Could not open the workshop."
        const val share = "Share"
        fun times(count: Int) = "x$count"
        fun helpers(word: String, count: Int) = "$word, $count ${Words.receipt.helpers}"
        const val offline = "Could not reach the workshop. Try again."
        const val denied = "The workshop did not approve this request."
    }
    object wall {
        const val photo = "Has your photo"
        const val card = "Card"
        const val cards = "Cards"
        const val envelope = "Envelope"
        const val tag = "Tag"
        const val broken = "Card updates stopped"
        const val retrying = "Trying again."
        const val queued = "Queued"
        const val fetching = "Fetching"
        const val made = "Made"
        const val not_made = "Not made"
        const val none_unsent = "Nothing unsent"
    }
    object stamp {
        const val cut = "Stopped by OpenShell"
        const val denied = "Blocked"
        const val refused = "Refused"
        const val not_cut = "Not stopped"
        const val not_denied = "Not blocked"
        const val allowed = "Let back in"
        const val unchecked = "Not checked"
        const val none_open = "Nothing open"
        const val sent = "Sent (demo)"
        const val rebuilt = "Rebuilt"
        const val not_rebuilt = "Not rebuilt yet"
        const val unchanged = "Unchanged"
        const val changed = "Changed"
    }
    object hold {
        const val guide = "Hold to take it back"
        const val confirm = "Confirm"
    }
    object approve {
        const val allow = "Allow"
        const val deny = "Don't allow"
        fun question(helper: String) = "$helper wants to fetch your picture"
    }
    object receipt {
        const val title = "Receipt"
        const val checks = "Checks"
        const val download = "Open download"
        const val fetch = "New request"
        const val regrant = "Access again"
        const val helpers = "helpers"
        const val open = "Open receipt"
        const val card = "Open card"
        const val rebuilt = "rebuilt"
        const val already_sent = "already sent (demo)"
        const val guide = "No helper started"
        const val incomplete = "Not finished"
        const val superseded = "Replaced"
        const val unknown = "Unknown"
        const val N = "Cards affected"
        const val K = "Rebuilt clean"
        const val F = "Not rebuilt"
        const val pending = "Pending"
        const val unverified = "Unverified"
        const val S = "Already sent (demo)"
        const val U = "Other items unchanged"
        const val U_changed = "Other items changed"
        const val U_unknown = "Other items unchecked"
        const val D = "Released after take-back (demo)"
        const val plus = "+"
        const val equals = "="
    }
    object loader {
        const val loading = "Loading"
        const val ready = "Ready"
        const val guide = "Still loading. Skip?"
        const val skip = "Skip"
    }
    object draw {
        const val busy = "Workshop busy. Checking every 10 seconds."
        const val make = "Make cards"
        const val making = "Making cards..."
        const val label = "Draw your face"
        const val clear = "Clear"
        const val position = "Position"
        const val guide = "Use the arrow keys to move. Hold Shift to draw."
    }
    object common {
        const val brand = "Say Uncheese"
        const val restart = "Start over"
        const val expired = "Session expired"
        const val offline = "Check your connection"
        const val takenBack = "Taken back"
        const val retry = "Try again"
        const val guide = "Counts do not add up"
    }
}
