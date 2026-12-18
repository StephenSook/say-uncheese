"""Compare operations with a separate in-memory account of each version."""

from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st

from services.ledger.ledger import Denied, Fence, Ledger
from tests.ledger.helpers import A, B, draw, rows, verify_draw


class Model:
    def __init__(self, db):
        self.db = db
        self.rev = 0
        self.active = {}
        self.withdrawn = {}
        self.cards = {}
        self.stage = {}
        self.fences = {}
        self.replaced = {}
        self.releases = []
        self.withdrawals = {}

    def consent(self, action, photo):
        if action == "grant" and photo in self.withdrawn:
            with pytest.raises(Denied):
                self.db.grant(photo)
        elif action == "grant" and photo in self.active:
            assert self.db.grant(photo) == self.active[photo]
        elif action == "restore" and photo not in self.withdrawn:
            with pytest.raises(Denied):
                self.db.restore(photo, self.rev)
        elif action in ("grant", "restore"):
            self.rev += 1
            if action == "grant":
                assert self.db.grant(photo) == self.rev
            else:
                assert self.db.restore(photo, self.withdrawn.pop(photo)) == self.rev
            self.active[photo] = self.rev
        elif photo in self.withdrawn:
            assert self.db.take_back(photo).revision == self.withdrawn[photo]
        else:
            self.rev += 1
            self.withdrawn[photo] = self.rev
            del self.active[photo]
            affected = {
                v
                for v, (_, inputs) in self.cards.items()
                if photo in inputs and self.stage[v] not in ("sent", "superseded")
            }
            result = self.db.take_back(photo)
            assert result.revision == self.rev
            assert result.superseded == sorted(affected)
            self.withdrawals[photo, self.rev] = affected
            pairs = rows(self.db, "SELECT replaces,id FROM versions WHERE replaces IS NOT NULL")
            assert Counter(old for old, _ in pairs) == Counter(set(self.replaced) | affected)
            for old, new in pairs:
                if old not in affected:
                    assert self.replaced[old] == new
                    continue
                assert new not in self.cards
                card, inputs = self.cards[old]
                self.stage[old] = "superseded"
                self.replaced[old] = new
                self.cards[new] = (card, inputs - {photo})
                self.stage[new] = "render"
            self.check()
        assert self.db.revision == self.rev

    def queue(self, card, inputs):
        if inputs.intersection(self.withdrawn):
            with pytest.raises(Denied):
                self.db.queue(card, inputs, self.rev)
            return
        v = self.db.queue(card, inputs, self.rev)
        assert v not in self.cards
        self.cards[v] = (card, inputs)
        self.stage[v] = "render"
        return v

    def step(self, action, v):
        inputs = self.cards[v][1]
        stage = self.stage[v]
        if action == "render":
            if stage != "render":
                with pytest.raises(Denied):
                    self.db.render(v, draw)
                return
            self.db.render(v, draw)
            self.stage[v] = "collect"
        elif action == "collect":
            if stage != "collect":
                with pytest.raises(Denied):
                    self.db.collect(v)
                return
            self.db.collect(v)
            self.stage[v] = "deliver"
        elif action == "authorize":
            if stage != "deliver" or inputs.intersection(self.withdrawn):
                with pytest.raises(Denied):
                    self.db.authorize(v, self.rev)
                return
            self.fences[v] = self.db.authorize(v, self.rev)
            assert self.fences[v] == Fence(v, self.rev)
            self.releases.append((v, "authorize", self.rev))
        else:
            fence = self.fences.get(v)
            if (
                stage != "deliver"
                or not fence
                or fence.revision != self.rev
                or inputs.intersection(self.withdrawn)
            ):
                with pytest.raises(Denied):
                    self.db.send(v, fence or Fence(v, self.rev))
                return
            assert self.db.send(v, fence) == draw(sorted(inputs))
            self.stage[v] = "sent"
            self.releases.append((v, "send", self.rev))

    def check(self):
        assert dict(rows(self.db, "SELECT id,state FROM versions")) == self.stage
        assert dict(rows(self.db, "SELECT version,stage FROM jobs")) == {
            v: s for v, s in self.stage.items() if s not in ("sent", "superseded")
        }
        assert dict(rows(self.db, "SELECT id,card FROM versions")) == {
            v: card for v, (card, _) in self.cards.items()
        }
        assert set(rows(self.db, "SELECT version,asset FROM dependencies")) == {
            (v, asset) for v, (_, inputs) in self.cards.items() for asset in inputs
        }
        assert set(
            rows(self.db, "SELECT replaces,id FROM versions WHERE replaces IS NOT NULL")
        ) == set(self.replaced.items())
        assert rows(
            self.db,
            """SELECT version,kind,revision FROM events
                                WHERE kind IN ('authorize','send') ORDER BY seq""",
        ) == list(dict.fromkeys(self.releases))

    def audit_history(self):
        # Replay by event order, including authorizations invalidated later.
        grants = {}
        rev = 0
        dead = set()
        for action, photo, v, recorded in rows(
            self.db, "SELECT kind,asset,version,revision FROM events ORDER BY seq"
        ):
            if photo:
                rev += 1
                if action == "grant":
                    grants[photo] = rev
                else:
                    del grants[photo]
            assert recorded == rev
            if v is None:
                continue
            assert v not in dead
            if action in ("queue", "authorize", "send"):
                stored = dict(
                    rows(
                        self.db,
                        """SELECT asset,grant_revision
                                               FROM dependencies WHERE version=?""",
                        v,
                    )
                )
                assert stored == {a: grants[a] for a in self.cards[v][1]}
            if action in ("supersede", "send"):
                dead.add(v)
        assert rev == self.rev


actions = ("grant", "withdraw", "restore", "queue", "render", "collect", "authorize", "send")
stages = {"render": "render", "collect": "collect", "authorize": "deliver", "send": "deliver"}


@settings(max_examples=200, deadline=None, derandomize=True)
@given(st.lists(st.tuples(st.sampled_from(actions), st.integers(0, 255)), min_size=48, max_size=48))
def test_interleavings(schedule):
    with (
        TemporaryDirectory() as tmp,
        closing(Ledger(Path(tmp) / "run.sqlite", verify_release=verify_draw)) as ledger,
    ):
        model = Model(ledger)
        for photo in (A, B):
            for i in range(10):
                ledger.pin_recipe(str(i), photo, '{"template":"clean"}')
            model.consent("grant", photo)
        for i in range(10):
            v = model.queue(str(i), ({A}, {B}, {A, B})[i % 3])
            for step in ("render", "collect", "authorize", "send")[: i % 5]:
                model.step(step, v)
        model.check()
        distinct_cards = {card for card, _ in model.cards.values()}
        event(
            f"Initial cards={len(distinct_cards)}, photos={len(model.active)}, "
            f"actions={len(schedule)}"
        )
        for action, index in schedule:
            if action in ("grant", "withdraw", "restore"):
                model.consent(action, (A, B)[index % 2])
            elif action == "queue":
                model.queue(str(index % 10), ({A}, {B}, {A, B}, set())[index % 4])
            else:
                # Prefer actionable jobs, but also retry stale and out-of-order work.
                targets = [v for v, s in model.stage.items() if s == stages[action]]
                if not targets or index % 4 == 0:
                    targets = list(model.cards)
                model.step(action, targets[index % len(targets)])
        model.check()
        if model.replaced:
            event("At least one version superseded")
        if len(set(op for op, _ in schedule)) == len(actions):
            event("All operation types drawn")
        # Finish every pending version, including cascading replacements.
        for v in model.cards:
            for action, stage in stages.items():
                if model.stage[v] == stage:
                    model.step(action, v)
        assert set(model.stage.values()) <= {"sent", "superseded"}
        model.check()
        model.audit_history()
        for (photo, rev), affected in model.withdrawals.items():
            report = ledger.accounting(photo, rev)
            assert report["D"] == 0
            assert report["N"] == len(affected)
            failed = sum(model.stage[model.replaced[v]] == "superseded" for v in affected)
            passed = sum(model.stage[model.replaced[v]] == "sent" for v in affected)
            assert report["K"] == passed
            assert report["F"] == report["failed"] == failed
            assert report["pending"] == 0
            assert report["F"] + report["K"] == len(affected)
            assert {r["old_version_id"]: r["replacement_version_id"] for r in report["rows"]} == {
                old: model.replaced[old] for old in affected
            }
