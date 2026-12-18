"""Keep each asset's network rules in the ledger's consent transaction."""

import re
from collections.abc import Iterable, Mapping

UNSET = object()
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()+,;=:@/-]*")


def validate(rules=UNSET, rule=UNSET):
    """Copy and check the whole batch before taking the writer lock."""
    if rule is not UNSET:
        if rules is not UNSET:
            raise ValueError("Use either rule or rules, never both")
        if not isinstance(rule, Mapping):
            raise ValueError("rule must be a mapping")
        rules = (rule,)
    elif rules is UNSET:
        return []
    elif isinstance(rules, Mapping):
        rules = (rules,)
    elif isinstance(rules, str | bytes) or not isinstance(rules, Iterable):
        raise ValueError("rules must be an iterable of rule mappings")
    return [_validated(item) for item in rules]


def concrete_binary(path):
    return (
        type(path) is str
        and path.startswith("/")
        and all(part not in ("", ".", "..") for part in path.split("/")[1:])
        and not any(not c.isprintable() or c.isspace() or c in "*?[]{}\\\0" for c in path)
    )


def dns_name(host):
    """Compare DNS names in the same ASCII form on both sides."""
    try:
        return host.lower().encode("idna").decode("ascii").removesuffix(".")
    except UnicodeError:
        raise ValueError("rule.host must be a valid DNS name") from None


def _validated(item):
    if not isinstance(item, Mapping):
        raise ValueError("Each entry in rules must be a mapping")
    values = dict(item)
    if values.keys() - {"host", "port", "method", "path", "binary"}:
        raise ValueError("Unexpected rule field")
    binary = values.setdefault("binary", None)
    if binary is not None and not concrete_binary(binary):
        raise ValueError("rule.binary must be an absolute literal path or null")
    for field in ("host", "method", "path"):
        value = values.get(field)
        if type(value) is not str or not value.strip() or "\x00" in value:
            raise ValueError(f"rule.{field} must be a nonempty string without nulls")
    host = dns_name(values["host"])
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValueError("rule.host must be a literal host name without wildcards or a scheme")
    values["host"] = host
    port = values.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("rule.port must be an integer from 1 to 65535")
    if values["method"] != "GET":
        raise ValueError("rule.method must be GET")
    path = values["path"]
    if not _PATH.fullmatch(path) or "//" in path or {".", ".."}.intersection(path.split("/")):
        raise ValueError(
            "rule.path must be literal with one leading / and no %, // or dot segments"
        )
    return values


def add(db, asset_id, revision, rules):
    """Accept a single rule mapping or an iterable of rule mappings."""
    rules = validate(rules)
    # The existing primary key uses an empty string for all binaries.
    db.executemany(
        """INSERT INTO withdrawn_rules(asset_id,host,port,method,path,binary,withdrawal_revision)
           VALUES(:asset_id,:host,:port,:method,:path,:binary,:withdrawal_revision)
           ON CONFLICT(asset_id,host,port,method,path,binary) DO NOTHING""",
        (
            dict(rule, binary=rule["binary"] or "", asset_id=asset_id, withdrawal_revision=revision)
            for rule in rules
        ),
    )


def remove(db, asset_id):
    db.execute("DELETE FROM withdrawn_rules WHERE asset_id=?", (asset_id,))


def list_withdrawn(db):
    cursor = db.execute(
        """SELECT asset_id,host,port,method,path,NULLIF(binary,'') AS binary,withdrawal_revision
           FROM withdrawn_rules
           ORDER BY withdrawal_revision,host,port,method,path,binary"""
    )
    fields = [column[0] for column in cursor.description]
    return [dict(zip(fields, row, strict=True)) for row in cursor]
