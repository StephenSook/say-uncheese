"""Manage network withdrawals in the workshop's private consent ledger."""

import argparse
import fcntl
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from services.ledger import Denied, Ledger, withdrawn_rules

DEFAULT_LEDGER = Path(".run/ledger.db")


def concrete_binary(path):
    return (
        isinstance(path, str)
        and path.startswith("/")
        and all(part not in ("", ".", "..") for part in path.split("/")[1:])
        and not any(c.isspace() or c in "*?[]{}\\\0" for c in path)
    )


@dataclass(frozen=True)
class Rule:
    host: str
    port: int
    method: str
    path: str
    binary: str | None = None

    def __post_init__(self):
        if self.binary is not None and not concrete_binary(self.binary):
            raise ValueError("use a concrete absolute binary path")
        if not all(
            isinstance(s, str) and s and not any(c.isspace() for c in s)
            for s in (self.host, self.method, self.path)
        ):
            raise ValueError("expected a host, method and path")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if (
            not self.path.startswith("/")
            or "#" in self.path
            or any(c in s for s in (self.host, self.method, self.path) for c in "*?[")
        ):
            raise ValueError("use a concrete endpoint and absolute path without a query")


@dataclass
class Snapshot:
    revision: int
    rules: dict[str, list[Rule]]
    owners: dict[str, tuple[str, int]]
    history: list[dict]


def _owner_history(db):
    history = []
    labels = {}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='guard_history'").fetchone():
        return history, labels
    rows = db.execute("SELECT revision,event FROM guard_history ORDER BY revision")
    for number, (rev, data) in enumerate(rows, 1):
        event = json.loads(data)
        if (
            event["revision"] != number
            or not isinstance(event["reason"], str)
            or not event["reason"].strip()
        ):
            raise ValueError("invalid owner history")
        key = event["id"]
        if event["action"] == "withdraw" and key == f"w-{number}":
            event["rule"] = asdict(Rule(**event["rule"]))
            labels[rev] = key
        elif event["action"] != "restore" or not re.fullmatch(r"[wp]-[1-9][0-9]*", key):
            raise ValueError("invalid owner history")
        history.append(event)
    return history, labels


def _snapshot(db):
    revision = db.execute(
        "SELECT COALESCE(MAX(revision),0) FROM events WHERE asset IS NOT NULL"
    ).fetchone()[0]
    history, labels = _owner_history(db)

    rules, owners = {}, {}
    # Only product rows decide what is active. One take-back can cover several paths.
    for row in withdrawn_rules.list_withdrawn(db):
        rev = row.pop("withdrawal_revision")
        asset = row.pop("asset_id")
        key = labels.get(rev, f"p-{rev}")
        if owners.setdefault(key, (asset, rev)) != (asset, rev):
            raise ValueError("ambiguous withdrawal")
        if row["binary"] == "":
            row["binary"] = None
        rules.setdefault(key, []).append(Rule(**row))
    return Snapshot(revision, rules, owners, history)


@contextmanager
def _file_lock(path, *, initialize=False):
    if initialize:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            if path.stat().st_mode & 0o077:
                raise PermissionError("expected a private ledger")
            if not path.stat().st_size:
                raise OSError("empty ledger file")
        elif not initialize or os.fstat(lock.fileno()).st_size:
            raise FileNotFoundError("missing ledger")
        else:
            Ledger(path).close()
        if not os.fstat(lock.fileno()).st_size:
            lock.write("initialized\n")
            lock.flush()
            os.fsync(lock.fileno())
        yield


@contextmanager
def locked(path, *, initialize=False):
    # Never create a blank ledger on a guard read. The SQLite writer slot also
    # excludes product writers that do not use the CLI's file lock.
    with (
        _file_lock(path, initialize=initialize),
        closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        yield _snapshot(db)


class _OwnerLedger(Ledger):
    @contextmanager
    def _write(self):
        """Let grant, take_back and restore share the outer owner transaction."""
        if self.db.in_transaction:
            yield
        else:
            with super()._write():
                yield


def change(path, action, reason, *, rule=None, rule_id=None, asset_id=None):
    if not reason.strip():
        raise ValueError("give a reason")
    with _file_lock(path, initialize=True), closing(_OwnerLedger(path)) as owner, owner._write():
        before = _snapshot(owner.db)
        number = len(before.history) + 1
        event = {"revision": number, "action": action, "reason": reason}
        if action == "withdraw" and isinstance(rule, Rule):
            if asset_id is None:
                # Each standalone CLI rule has its own asset, even for identical grants.
                asset_id = sha256(os.urandom(32)).hexdigest()
                owner.grant(asset_id)
            row = dict(asdict(rule), binary=rule.binary or "")
            result = owner.take_back(asset_id, rule=row)
            if result.revision <= before.revision:
                raise ValueError("asset already withdrawn")
            event.update(id=f"w-{number}", asset_id=asset_id, rule=asdict(rule))
        elif action == "restore" and rule_id in before.owners:
            owner.restore(*before.owners[rule_id])
            event.update(id=rule_id)
        else:
            raise ValueError("expected a rule or an active withdrawal ID")
        owner.db.execute(
            "CREATE TABLE IF NOT EXISTS guard_history"
            "(revision INTEGER PRIMARY KEY,event TEXT NOT NULL)"
        )
        owner.db.execute(
            "INSERT INTO guard_history VALUES(?,?)", (owner.revision, json.dumps(event))
        )
        return event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    commands = parser.add_subparsers(dest="action", required=True)
    withdraw = commands.add_parser("withdraw")
    withdraw.add_argument("host")
    withdraw.add_argument("port", type=int)
    withdraw.add_argument("method")
    withdraw.add_argument("path")
    withdraw.add_argument("--binary", help="absolute executable path (default: all binaries)")
    withdraw.add_argument("--asset-id", help="existing asset digest (default: standalone rule)")
    restore = commands.add_parser("restore", help="restore all rules in this asset withdrawal")
    restore.add_argument("id")
    for command in (withdraw, restore):
        command.add_argument("--reason", required=True)
    commands.add_parser("list")
    args = parser.parse_args()
    try:
        if args.action == "list":
            with locked(args.ledger, initialize=True) as snapshot:
                result = {
                    "revision": len(snapshot.history),
                    "active": list(snapshot.rules),
                    "history": snapshot.history,
                }
        elif args.action == "withdraw":
            rule = Rule(args.host, args.port, args.method, args.path, args.binary)
            result = change(
                args.ledger, args.action, args.reason, rule=rule, asset_id=args.asset_id
            )
        else:
            result = change(args.ledger, args.action, args.reason, rule_id=args.id)
    except (Denied, ValueError, OSError, KeyError, TypeError, sqlite3.Error):
        parser.error("check the endpoint, asset, active ID, reason and ledger files")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
