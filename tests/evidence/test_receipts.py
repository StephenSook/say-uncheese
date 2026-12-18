import hashlib
import json

import pytest

from services.evidence.receipts import build_chain, verify


def make_chain():

    return build_chain([{"layer": "app", "a": "caf\u00e9"}, {"n": 2}, {"n": 3}])


def test_receipt_wire_format_and_json_round_trip():

    chain = make_chain()
    previous = b"say-uncheese/evidence/v1"
    for entry, body in zip(
        chain, ['{"a":"caf\u00e9","layer":"app"}'.encode(), b'{"n":2}', b'{"n":3}'], strict=True
    ):
        framed = b"".join(len(part).to_bytes(8, "big") + part for part in (previous, body))
        previous = hashlib.sha256(framed).digest()
        assert entry["hash"] == previous.hex()
    assert verify(json.loads(json.dumps(chain)), previous.hex()) is None
    assert verify(chain) is None


def test_changed_record():

    chain = make_chain()
    chain[1]["record"]["n"] = 4
    assert verify(chain) == (1, "changed")


def test_removed_record():

    chain = make_chain()
    del chain[1]
    assert verify(chain) == (1, "order")


def test_swapped_pair():

    chain = make_chain()
    chain[0], chain[1] = chain[1], chain[0]
    assert verify(chain) == (0, "order")


@pytest.mark.parametrize("keep", [0, 2])
def test_truncated_prefix_needs_stored_head(keep):

    chain = make_chain()
    assert verify(chain[:keep]) is None
    assert verify(chain[:keep], chain[-1]["hash"]) == (keep, "order")


def test_reject_non_json_numbers():

    with pytest.raises(ValueError):
        build_chain([{"n": float("nan")}])


@pytest.mark.parametrize(("field", "reason"), [("previous", "order"), ("hash", "changed")])
def test_tampered_link(field, reason):
    chain = make_chain()
    chain[1][field] = "0" * 64
    assert verify(chain) == (1, reason)


def test_appended_record_with_stored_head():
    chain = make_chain()
    head = chain[-1]["hash"]
    extended = build_chain([entry["record"] for entry in chain] + [{"n": 4}])
    assert verify(extended) is None
    assert verify(extended, head) == (len(extended), "order")


@pytest.mark.parametrize(("index", "failure"), [(0, 0), (-1, 2)])
def test_removed_edge_with_stored_head(index, failure):
    chain = make_chain()
    head = chain[-1]["hash"]
    del chain[index]
    assert verify(chain, head) == (failure, "order")


@pytest.mark.parametrize("entry", [None, [], "invalid", 1])
def test_malformed_entry(entry):
    assert verify([entry]) == (0, "changed")
    assert verify([make_chain()[0], entry]) == (1, "changed")


@pytest.mark.parametrize("chain", [None, {}, "", {"record": {}}, "invalid"])
def test_non_list_chain(chain):
    assert verify(chain) == (0, "changed")
