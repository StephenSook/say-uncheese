import XCTest
@testable import SayUncheese

final class VisitTests: XCTestCase {
    func testCompletedVisitKeepsTheFailureWithoutOfferingAnotherTry() throws {
        var wall = WallState()
        for event in try events().prefix(2) { wall.apply(event) }
        try send(&wall, "takeback.committed", ["revision": 2])
        try send(&wall, "card.not_rebuilt", ["card": "c9", "replaces": "c1", "reason": "render_failed"])
        try send(&wall, "receipt.ready", ["status": "incomplete"])
        XCTAssertTrue(wall.needsRetry)
        for status in ["complete", "already_taken_back"] {
            var finished = wall
            try send(&finished, "receipt.ready", ["status": status])
            XCTAssertFalse(finished.needsRetry)
            XCTAssertEqual(finished.stamps(for: finished.tiles[0]), [.notRebuilt])
            XCTAssertEqual(finished.tiles[0].reason, "Render failed")
        }
        wall.reconcile(try JSONDecoder().decode(Receipt.self, from: Data(#"{"state":"done"}"#.utf8)))
        XCTAssertFalse(wall.needsRetry)
        XCTAssertEqual(wall.stamps(for: wall.tiles[0]), [.notRebuilt])
    }

    func testNewResultReplacesThePreviewOnTheOriginalTile() throws {
        var wall = WallState()
        for event in try events().prefix(3) { wall.apply(event) }
        try send(&wall, "takeback.committed", ["revision": 2])
        for version in ["c9", "c10"] {
            let result = ["card": version, "replaces": "c1"]
            try send(&wall, "card.rebuilt", result)
            XCTAssertEqual(wall.tiles[0].version, version)
            XCTAssertEqual(wall.stamps(for: wall.tiles[0]), [.rebuilt])
            let before = wall.tiles
            try send(&wall, "card.rebuilt", result)
            XCTAssertEqual(wall.tiles, before)
        }
        for version in ["c10", "c11"] {
            let failed = ["card": version, "replaces": "c1", "reason": "render_failed"]
            try send(&wall, "card.not_rebuilt", failed)
            XCTAssertEqual(wall.tiles[0].version, "c1")
            XCTAssertEqual(wall.tiles[0].reason, "Render failed")
            XCTAssertEqual(wall.stamps(for: wall.tiles[0]), [.notRebuilt])
            let before = wall.tiles
            try send(&wall, "card.not_rebuilt", failed)
            XCTAssertEqual(wall.tiles, before)
        }
        try send(&wall, "card.rebuilt", ["card": "c12", "replaces": "c1"])
        XCTAssertNil(wall.tiles[0].reason)
        XCTAssertEqual(wall.tiles.map(\.version), ["c12", "c2"])
    }

    func testFailedRetryKeepsEarlierReceiptAvailableUntilLateFactsArrive() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        try send(&wall, "receipt.ready", ["status": "incomplete"])
        XCTAssertTrue(wall.beginRequest())
        wall.failure = .takeback
        wall.sending = false
        XCTAssertEqual(wall.receiptStatus, "incomplete")
        XCTAssertFalse(wall.busy)
        var retry = wall
        XCTAssertTrue(retry.beginRequest())
        try send(&wall, "policy.loaded", ["helper": "helper-2"])
        XCTAssertNil(wall.receiptStatus)
        try send(&wall, "receipt.ready", ["status": "complete"])
        XCTAssertNil(wall.failure)
        XCTAssertTrue(wall.complete)
    }

    func testCommitChecksWhileSendingAndReceiptFreesTheNextTry() throws {
        var wall = WallState()
        XCTAssertTrue(wall.beginRequest())
        try send(&wall, "takeback.committed", ["revision": 2])
        XCTAssertTrue(wall.checking)
        XCTAssertTrue(wall.sending)
        XCTAssertFalse(wall.beginRequest())
        try send(&wall, "receipt.ready", ["status": "incomplete"])
        XCTAssertFalse(wall.busy)
        XCTAssertTrue(wall.beginRequest())
        XCTAssertFalse(wall.beginRequest())
    }

    func testOnlyOneRequestAndCheckAfterCommitInEitherOrder() throws {
        for late in [false, true] {
            var wall = WallState()
            XCTAssertTrue(wall.beginRequest())
            XCTAssertFalse(wall.beginRequest())
            if !late { try send(&wall, "takeback.committed", ["revision": 2]) }
            wall.failure = .takeback
            wall.sending = false
            if late {
                XCTAssertFalse(wall.checking)
                try send(&wall, "takeback.committed", ["revision": 2])
            }
            XCTAssertTrue(wall.checking)
            XCTAssertFalse(wall.beginRequest())
            wall.checking = false
            wall.failure = .stuck
            var retry = wall
            XCTAssertTrue(retry.beginRequest())
            XCTAssertFalse(retry.beginRequest())
            try send(&wall, "receipt.ready", ["status": "complete"])
            XCTAssertNil(wall.failure)
            XCTAssertFalse(wall.checking)
        }
    }

    func testOnlyTheNewestRoutineResultShowsUntilRebuild() throws {
        var wall = WallState()
        for event in try events().prefix(29) { wall.apply(event) }
        let helper = ["helper": "helper-1"]
        try send(&wall, "download.none_open", helper)
        XCTAssertTrue(wall.stamps(for: wall.tiles[1]).isEmpty)
        for fact in [HelperFact.denied, .refused, .denied] {
            try send(&wall, fact.rawValue, helper)
            XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [try XCTUnwrap(fact.verdict)])
        }
        try send(&wall, "card.rebuilt", ["card": "c9", "replaces": "c2"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.rebuilt])
    }

    func testWarningsSurviveNotMadeAndBothRebuildResults() throws {
        var wall = WallState()
        for event in try events().prefix(3) { wall.apply(event) }
        try send(&wall, "takeback.committed", ["revision": 2])
        let helper = ["helper": "helper-1"]
        try send(&wall, "fetch.could_not_check", helper)
        XCTAssertTrue(wall.stamps(for: wall.tiles[0]).contains(.unchecked))
        try send(&wall, "download.not_cut", helper)
        try send(&wall, "regrant.allowed", helper)
        try send(&wall, "card.rebuilt", ["card": "c9", "replaces": "c1"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[0]), [.unchecked, .notCut, .allowed, .rebuilt])
        try send(&wall, "fetch.not_denied", helper)
        try send(&wall, "regrant.could_not_check", helper)
        try send(&wall, "card.not_rebuilt", ["card": "c10", "replaces": "c2", "reason": "failed"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.notCut, .notDenied, .unchecked, .notRebuilt])
    }

    func testSecondPolicyDropsOnlyThatHelpersFacts() throws {
        var wall = WallState()
        for event in try events().prefix(29) { wall.apply(event) }
        let first = ["helper": "helper-1"]
        for fact in ["policy.loaded", "download.cut", "fetch.denied", "regrant.refused", "card.none_unsent"] {
            try send(&wall, fact, first)
        }
        try send(&wall, "regrant.refused", ["helper": "helper-2"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.refused])
        try send(&wall, "policy.loaded", first)
        XCTAssertEqual(wall.facts["helper-1"], [.policy])
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [])
        XCTAssertEqual(wall.stamps(for: wall.tiles[2]), [.refused])
        try send(&wall, "download.not_cut", first)
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.notCut])
    }

    @MainActor
    func testNotMadeIsSpokenOnceAndReplacedByTheResult() throws {
        var wall = WallState()
        let speech = WallAnnouncements()
        for event in try events().prefix(3) { wall.apply(event) }
        try send(&wall, "card.failed", ["helper": "helper-1", "card": "c1"])
        XCTAssertEqual(speech.deliver(wall), ["Card 1, Not made"])
        try send(&wall, "takeback.committed", ["revision": 2])
        XCTAssertEqual(wall.tiles.map(wall.stamps), [[.notMade], [.notMade]])
        XCTAssertEqual(speech.deliver(wall), ["Card 2, Not made"])
        try send(&wall, "policy.loaded", ["helper": "helper-1"])
        XCTAssertTrue(speech.deliver(wall).isEmpty)
        try send(&wall, "download.cut", ["helper": "helper-1"])
        try send(&wall, "fetch.denied", ["helper": "helper-1"])
        XCTAssertEqual(wall.tiles.map(wall.stamps), [[.cut, .denied], [.notMade]])
        XCTAssertEqual(speech.deliver(wall), ["Card 1, Stopped by OpenShell", "Card 1, Blocked"])
        try send(&wall, "card.rebuilt", ["card": "c9", "replaces": "c2"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.rebuilt])
        try send(&wall, "card.not_rebuilt", ["card": "c10", "replaces": "c1", "reason": "failed"])
        XCTAssertEqual(wall.stamps(for: wall.tiles[0]), [.cut, .notRebuilt])
    }

    private func send(_ wall: inout WallState, _ name: String, _ data: [String: Any]) throws {
        let row: [String: Any] = ["seq": wall.lastSeq + 1, "time": Date().ISO8601Format(),
                                  "name": name, "data": data]
        let event = try JSONDecoder().decode(WorkshopEvent.self, from: JSONSerialization.data(withJSONObject: row))
        if case .unknown = event.data { XCTFail(name) }
        wall.apply(event)
    }

    func testDownloadFollowsTheLastFailureUntilAnotherCardIsMade() throws {
        var wall = WallState()
        for event in try events().prefix(9) { wall.apply(event) }
        let helper = ["helper": "helper-1"]
        var later = wall
        try send(&later, "card.failed", ["helper": "helper-1", "card": "c1"])
        try send(&later, "card.made", ["helper": "helper-1", "card": "c2"])
        try send(&later, "takeback.committed", ["revision": 2])
        try send(&later, "download.cut", helper)
        XCTAssertEqual(later.tiles.prefix(2).map(later.stamps), [[.cut], []])

        var noFailure = wall
        try send(&noFailure, "card.made", ["helper": "helper-1", "card": "c1"])
        try send(&noFailure, "takeback.committed", ["revision": 2])
        try send(&noFailure, "download.cut", helper)
        XCTAssertEqual(noFailure.tiles.prefix(2).map(noFailure.stamps), [[], [.cut]])
        try send(&noFailure, "card.rebuilt", ["card": "c9", "replaces": "c1"])
        XCTAssertEqual(noFailure.stamps(for: noFailure.tiles[0]), [.rebuilt])

        try send(&wall, "card.made", ["helper": "helper-1", "card": "c2"])
        try send(&wall, "card.failed", ["helper": "helper-1", "card": "c1"])
        try send(&wall, "takeback.committed", ["revision": 2])
        for fact in [HelperFact.cut, .notCut] {
            try send(&wall, fact.rawValue, helper)
            XCTAssertTrue(wall.stamps(for: wall.tiles[0]).contains(try XCTUnwrap(fact.verdict)))
            XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [])
        }
    }

    @MainActor
    func testPhotoAndSentLabelsStayOnTheReleasedCard() throws {
        var wall = WallState()
        let speech = WallAnnouncements()
        let log = try events()
        for item in log.prefix(15) { wall.apply(item) }
        XCTAssertEqual(speech.deliver(wall), ["Card 1, Has your photo"])
        wall.apply(log[15])
        XCTAssertEqual(speech.deliver(wall), ["Card 1, Already sent (demo)"])
        for item in log.dropFirst(16) { wall.apply(item) }
        XCTAssertEqual(wall.stamps(for: wall.tiles[0]).first?.word, Words.wall.photo)
        XCTAssertFalse(wall.stamps(for: wall.tiles[1]).contains { $0.word == Words.wall.photo })
    }

    func testChecksUseOnlyCurrentHelperFacts() throws {
        var wall = WallState()
        for event in try events().prefix(29) { wall.apply(event) }
        XCTAssertTrue(wall.checks.isEmpty)
        let first = ["helper": "helper-1"]
        let second = ["helper": "helper-2"]
        try send(&wall, "fetch.denied", first)
        try send(&wall, "fetch.not_denied", first)
        try send(&wall, "fetch.not_denied", first)
        try send(&wall, "fetch.could_not_check", second)
        try send(&wall, "regrant.could_not_check", first)
        try send(&wall, "regrant.allowed", second)
        try send(&wall, "download.not_cut", second)
        XCTAssertEqual(wall.checks.map { $0.stamps.map(\.label) }, [
            ["Not stopped"], ["Not blocked", "Not checked"], ["Let back in", "Not checked"]
        ])
        try send(&wall, "policy.loaded", second)
        XCTAssertEqual(wall.checks.map(\.label), ["New request", "Access again"])
        try send(&wall, "receipt.ready", ["status": "incomplete"])
        try send(&wall, "regrant.could_not_check", second)
        XCTAssertEqual(wall.checks.map(\.label), ["Access again"])
        XCTAssertEqual(wall.checks.first?.stamps.map(\.label), ["Not checked"])
        try send(&wall, "policy.loaded", second)
        wall.reconcile(try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json")))
        XCTAssertTrue(wall.checks.isEmpty)
    }

    func testScriptedVisit() throws {
        // tests/web/scripted_api.py with all drafts approved in order.
        var wall = WallState()
        let helpers = ["helper-1", "helper-2", "helper-3"]
        try send(&wall, "workshop.ready", ["helpers": helpers])
        let templates = ["globe-v1", "foil-v1", "foil-v1", "post-v1", "post-v1", "globe-v1", "envelope-v1", "tag-v1"]
        for (i, template) in templates.enumerated() {
            try send(&wall, "card.queued", ["card": "c\(i + 1)", "helper": helpers[i < 6 ? i / 2 : i - 6],
                                           "template": template, "picture": i < 6])
        }
        for helper in helpers {
            try send(&wall, "access.requested", ["helper": helper, "request": "draft-\(helper)", "method": "GET",
                                                 "host": "picture.invalid", "path": "/p/drawing", "binary": "/bin/fetch"])
        }
        XCTAssertEqual(wall.requests.map(\.helper), helpers)
        for (helper, cards) in zip(helpers, [["c1", "c2"], ["c3"], ["c5", "c6"]]) {
            try send(&wall, "grant.loaded", ["helper": helper, "request": "draft-\(helper)"])
            for card in cards {
                try send(&wall, "card.fetching", ["helper": helper, "card": card])
                try send(&wall, "card.made", ["helper": helper, "card": card])
                if card == "c1" { try send(&wall, "card.released", ["card": card, "recipient": "mock-recipient"]) }
            }
        }
        try send(&wall, "card.failed", ["helper": "helper-2", "card": "c4"])
        try send(&wall, "takeback.committed", ["revision": 2])
        for helper in helpers { try send(&wall, "policy.loaded", ["helper": helper]) }
        for helper in helpers {
            let download = helper == "helper-2" ? "download.cut" : "download.none_open"
            for fact in [download, "fetch.denied", "regrant.refused"] { try send(&wall, fact, ["helper": helper]) }
        }
        for (old, new) in zip(2...5, 9...12) {
            try send(&wall, "card.rebuilt", ["card": "c\(new)", "replaces": "c\(old)"])
        }
        try send(&wall, "card.not_rebuilt", ["card": "c13", "replaces": "c6", "reason": "failed"])
        try send(&wall, "receipt.ready", ["status": "complete"])
        XCTAssertEqual(wall.receiptStatus, "complete")
        XCTAssertTrue(wall.requests.isEmpty)
        XCTAssertEqual(wall.tiles.map(\.version), ["c1", "c9", "c10", "c11", "c12", "c6", "c7", "c8"])
        XCTAssertEqual(wall.tiles.map(wall.stamps), [
            [.photo, .sent], [.rebuilt], [.rebuilt], [.cut, .rebuilt], [.rebuilt], [.notRebuilt], [], []
        ])
        let json = #"""
        {"state":"done","takeback":"complete","N":5,"K":4,"F":1,"pending":0,"unverified":0,"S":1,"D":0,"U":2,
         "cards":[{"card":"c1","state":"already_sent"},{"card":"c2","state":"rebuilt"},{"card":"c3","state":"rebuilt"},
          {"card":"c4","state":"failed"},{"card":"c5","state":"rebuilt"},{"card":"c6","state":"not_rebuilt"},
          {"card":"c7","state":"unchanged","template":"envelope-v1"},{"card":"c8","state":"unchanged","template":"tag-v1"},
          {"card":"c9","state":"rebuilt"},{"card":"c10","state":"rebuilt"},{"card":"c11","state":"rebuilt"},
          {"card":"c12","state":"rebuilt"},{"card":"c13","state":"not_rebuilt"}],
         "rows":[{"withdrawal_revision":2,"old_version_id":2,"replacement_version_id":9,"status":"passed"},
          {"withdrawal_revision":2,"old_version_id":3,"replacement_version_id":10,"status":"passed"},
          {"withdrawal_revision":2,"old_version_id":4,"replacement_version_id":11,"status":"passed"},
          {"withdrawal_revision":2,"old_version_id":5,"replacement_version_id":12,"status":"passed"},
          {"withdrawal_revision":2,"old_version_id":6,"replacement_version_id":13,"status":"failed"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        let before = wall
        wall.reconcile(receipt)
        XCTAssertEqual(wall, before)
        let summary = ReceiptSummary(receipt)
        XCTAssertEqual(summary.headline, Words.common.takenBack)
        XCTAssertEqual(summary.check, "4 + 1 = 5")
        XCTAssertEqual(wall.checks.map(\.label), ["Open download", "New request", "Access again"])
        XCTAssertEqual(wall.checks.map { $0.stamps.map(\.label) }, [
            ["Stopped by OpenShell", "Nothing open, 2 helpers"], ["Blocked, 3 helpers"], ["Refused, 3 helpers"]
        ])
        XCTAssertNil(wall.checks[0].stamps.first?.multiplier)
        XCTAssertEqual(wall.checks[1].stamps.first?.multiplier, "x3")
        XCTAssertEqual(summary.cards.map(\.label), wall.tiles.map(\.label))
        XCTAssertEqual(summary.cards.map(\.kind),
                       [.sent, .rebuilt, .rebuilt, .rebuilt, .rebuilt, .notRebuilt, .unchanged, .unchanged])
    }

    func testReceiptUsesReplacementResultsAndPlainComparisons() throws {
        let json = #"""
        {"state":"done","rows":[
          {"old_version_id":1,"replacement_version_id":9,"withdrawal_revision":2,"status":"passed"},
          {"old_version_id":2,"replacement_version_id":10,"withdrawal_revision":2,"status":"failed"}],
         "cards":[{"card":"c1","state":"failed"},{"card":"c2","state":"failed"},{"card":"c3","state":"failed"},
          {"card":"c7","template":"envelope-v1","state":"unchanged"},
          {"card":"c8","template":"tag-v1","state":"changed"},
          {"card":"c10","state":"not_rebuilt"},{"card":"c9","state":"rebuilt"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        XCTAssertEqual(ReceiptSummary(receipt).cards.map { $0.kind?.word },
                       ["Rebuilt", "Not rebuilt yet", "Not made", "Unchanged", "Changed"])
    }

    func testPlainItemsKeepTheirNamesAndHaveNoHelperStamps() throws {
        var wall = WallState()
        for event in try events() { wall.apply(event) }
        XCTAssertEqual(wall.tiles.map(\.label), (1...6).map { "Card \($0)" } + ["Envelope", "Tag"])
        XCTAssertEqual(wall.tiles.suffix(2).map(wall.stamps), [[], []])
        XCTAssertEqual(wall.tiles.suffix(2).map(\.sticker), [.none, .none])
        let json = #"""
        {"state":"done","cards":[{"card":"c1","state":"rebuilt"},
          {"card":"c7","template":"envelope-v1","state":"unchanged"},
          {"card":"c8","template":"tag-v1","state":"changed"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        XCTAssertEqual(ReceiptSummary(receipt).cards.map(\.label), ["Card 1", "Envelope", "Tag"])
    }
}
