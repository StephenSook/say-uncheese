"""Build a helper policy that refuses every withdrawn picture at the HTTP layer."""

import re
from collections.abc import Iterable, Mapping

import yaml

from services.ledger import withdrawn_rules

ORIGIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{21,99}")


def replacement_policy(base: Mapping, host: str, worker: str, rules: Iterable[Mapping]) -> bytes:
    """Use the ledger's literal paths, without changing the helper's boot policy."""
    if not isinstance(base, Mapping):
        raise ValueError("base must be a parsed helper policy mapping")
    network = base.get("network_policies")
    if not isinstance(network, Mapping):
        raise ValueError("base.network_policies must be a mapping")
    if "picture" in network:
        raise ValueError("Use the boot policy without a picture rule")
    if not withdrawn_rules.concrete_binary(worker):
        raise ValueError("worker must be an absolute literal binary path")
    if not isinstance(host, str) or not host:
        raise ValueError("host must be the picture host name")
    if not isinstance(rules, Iterable) or isinstance(rules, str | bytes | Mapping):
        raise ValueError("rules must be an iterable of withdrawn picture rules")

    paths = set()
    for row in rules:
        if not isinstance(row, Mapping):
            raise ValueError("Each entry in rules must be a ledger rule mapping")
        # list_withdrawn also identifies the asset and the withdrawal revision.
        fields = {k: v for k, v in row.items() if k not in ("asset_id", "withdrawal_revision")}
        (rule,) = withdrawn_rules.validate(rule=fields)
        if rule["host"] != withdrawn_rules.dns_name(host):
            raise ValueError("rule.host must match the picture host")
        if rule["port"] != 443:
            raise ValueError("rule.port must be 443")
        if rule["binary"] not in (None, worker):
            raise ValueError("rule.binary must be the worker path or null")
        path = rule["path"]
        if not path.startswith("/p/") or not ORIGIN_ID.fullmatch(path[3:]):
            raise ValueError("rule.path must be /p/ followed by a valid origin id")
        paths.add(path)
    if not paths:
        raise ValueError("rules must include at least one withdrawn picture")

    ordered = sorted(paths)
    endpoint = {
        "host": host,
        "port": 443,
        "protocol": "rest",
        "enforcement": "enforce",
        "rules": [{"allow": {"method": "GET", "path": p}} for p in ordered],
        "deny_rules": [
            {"method": "GET", "path": p + suffix} for p in ordered for suffix in ("", "/")
        ],
    }
    picture = {"name": "picture", "endpoints": [endpoint], "binaries": [{"path": worker}]}
    policy = {**base, "network_policies": {**network, "picture": picture}}
    return yaml.safe_dump(policy, sort_keys=True).encode()
