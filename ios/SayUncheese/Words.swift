enum Words {
    enum wall {
        static let photo = "Has your photo"
        static let card = "Card"
        static let cards = "Cards"
        static let envelope = "Envelope"
        static let tag = "Tag"
        static let broken = "Card updates stopped"
        static let retrying = "Trying again."
        static let queued = "Queued"
        static let fetching = "Fetching"
        static let made = "Made"
        static let not_made = "Not made"
        static let none_unsent = "Nothing unsent"
    }

    enum stamp {
        static let cut = "Stopped by OpenShell"
        static let denied = "Blocked"
        static let refused = "Refused"
        static let not_cut = "Not stopped"
        static let not_denied = "Not blocked"
        static let allowed = "Let back in"
        static let unchecked = "Not checked"
        static let none_open = "Nothing open"
        static let sent = "Sent (demo)"
        static let rebuilt = "Rebuilt"
        static let not_rebuilt = "Not rebuilt yet"
        static let unchanged = "Unchanged"
        static let changed = "Changed"
    }

    enum hold {
        static let guide = "Hold to take it back"
        static let confirm = "Confirm"
    }

    enum receipt {
        static let title = "Receipt"
        static let checks = "Checks"
        static let download = "Open download"
        static let fetch = "New request"
        static let regrant = "Access again"
        static let helpers = "helpers"
        static let open = "Open receipt"
        static let card = "Open card"
        static let rebuilt = "rebuilt"
        static let already_sent = "already sent (demo)"
        static let guide = "No helper started"
        static let incomplete = "Not finished"
        static let superseded = "Replaced"
        static let unknown = "Unknown"
        static let N = "Cards affected"
        static let K = "Rebuilt clean"
        static let F = "Not rebuilt"
        static let pending = "Pending"
        static let unverified = "Unverified"
        static let S = "Already sent (demo)"
        static let U = "Other items unchanged"
        static let U_changed = "Other items changed"
        static let U_unknown = "Other items unchecked"
        static let D = "Released after take-back (demo)"
        static let plus = "+"
        static let equals = "="
    }

    enum loader {
        static let loading = "Loading"
        static let ready = "Ready"
        static let guide = "Still loading. Skip?"
        static let skip = "Skip"
    }

    enum draw {
        static let busy = "Workshop busy. Checking every 10 seconds."
        static let make = "Make cards"
        static let making = "Making cards..."
        static let label = "Draw your face"
        static let clear = "Clear"
        static let position = "Position"
        static let guide = "Use the arrow keys to move. Hold Shift to draw."
    }

    enum common {
        static let brand = "Say Uncheese"
        static let restart = "Start over"
        static let expired = "Session expired"
        static let offline = "Check your connection"
        static let takenBack = "Taken back"
        static let retry = "Try again"
        static let guide = "Counts do not add up"
    }

    // App navigation, permissions and errors have no component keys on the web.
    enum native {
        static let apiMissing = "API address missing."
        static let blank = "Blank"
        static let drawing = "Drawing"
        static let startFailed = "Could not start the workshop."
        static let make = "Make cards"
        static let doodle = "Use a doodle"
        static let accessKey = "Owner key"
        static let removeKey = "Remove key"
        static let keyFailed = "Could not save the key."
        static let usePhoto = "Use my photo"
        static let consent = "Send my photo to make cards?"
        static let agree = "Yes, choose a photo"
        static let photoRefused = "The workshop refused this photo."
        static let photoFailed = "Could not send the photo."
        static let drawInstead = "Draw instead"
        static let title = "Say Uncheese"
        static let close = "Close"
        static func multiplier(_ count: Int) -> String { "x\(count)" }
        static func counted(_ word: String, _ count: Int) -> String { "\(word), \(count) \(receipt.helpers)" }

        static let receiptFailed = "Could not load the receipt."
        static let sendFailed = "Could not withdraw. Try again."
        static let approvalFailed = "Could not approve."
        static let allow = "Allow"
        static let decline = "Don't allow"

        static func count(_ label: String, _ value: Int) -> String { "\(label): \(value)" }
        static func verdict(_ card: String, _ word: String) -> String { "\(card), \(word)" }
        static func openCard(_ card: Int) -> String { "Open card \(card)" }
        static func approval(_ helper: String) -> String { "\(helper) wants to fetch your picture" }
        static func position(_ x: Int, _ y: Int) -> String { draw.position + " \(x), \(y). " + draw.guide }

        static func waiting(_ estimate: String?) -> String {
            guard let estimate, !estimate.isEmpty, estimate != draw.busy,
                  estimate != "The workshop is busy. Please try again." else { return draw.busy }
            return draw.busy + "\n" + estimate
        }
    }
}
