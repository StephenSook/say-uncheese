package app.sayuncheese.android.ui

object Words {
    object wall {
        const val cards = "Cards"
        const val queued = "Queued"
        const val fetching = "Fetching"
        const val made = "Made"
        const val none_unsent = "Nothing unsent"
        const val unavailable = "Card unavailable"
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
        const val sent = "Sent"
        const val rebuilt = "Rebuilt"
        const val not_rebuilt = "Not rebuilt yet"
    }
    object hold {
        const val label = "Hold to withdraw"
        const val confirm = "Confirm"
        const val cancel = "Cancel"
        const val question = "Withdraw your drawing?"
    }
    object approve {
        const val allow = "Allow"
        const val deny = "Don't allow"
        fun question(helper: String) = "Allow $helper to use your drawing?"
    }
    object receipt {
        const val guide = "No helper started"
        const val incomplete = "Not finished"
        const val superseded = "Replaced"
        const val unknown = "Unknown"
        const val N = "Cards affected"
        const val K = "Rebuilt clean"
        const val F = "Not rebuilt"
        const val pending = "Pending"
        const val unverified = "Unverified"
        const val S = "Already sent"
        const val U = "Other items unchanged"
        const val U_changed = "Other items changed"
        const val U_unknown = "Other items unchecked"
        const val D = "Released after take-back"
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
        const val label = "Draw your face"
        const val clear = "Clear"
        const val position = "Position"
        const val guide = "Use the arrow keys to move. Hold Shift to draw."
    }
    object common {
        const val takenBack = "Taken back"
        const val retry = "Try again"
        const val guide = "Counts do not add up"
    }
}
