"""Only a room with the worker's exact OS04 policy can keep the control download."""

import json
import os
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from eval.run_cut_pair import eval_policy
from services.broker.helpers import Decision
from services.ledger import Ledger
from services.workshop.live import LiveEnvironment
from services.workshop.live_facts import SCENE_BACKGROUND_DONE
from services.workshop.service import Workshops
from tests.workshop import test_live_environment as replay

stack = replay.stack
POLICY = Path(__file__).resolve().parents[2] / "policy"
BASE = POLICY / "helper.base.yaml"


def ordinary_policy(source, settings):
    policy = yaml.safe_load((POLICY / source).read_bytes())
    rules = policy["network_policies"]
    rules["card_intake"]["endpoints"][0]["port"] = settings.intake_port
    if "backgrounds" in rules:
        rules["backgrounds"]["endpoints"][0]["host"] = settings.background_host
    return yaml.safe_dump(policy, sort_keys=False).encode()


def test_ordinary_policies_use_the_configured_intake_port(stack):
    settings = replace(stack.settings, intake_port=18091)
    env = LiveEnvironment("room", stack.path, settings)
    env._policies()
    for path in (env.base, env.boundary):
        rules = yaml.safe_load(path.read_bytes())["network_policies"]
        assert rules["card_intake"]["endpoints"][0]["port"] == settings.intake_port


def test_only_the_opted_in_room_keeps_the_rule_at_boot_and_withdrawal(stack, tmp_path):
    env = stack.env
    settings = stack.settings
    request = eval_policy(BASE, settings.background_host, env.root / "core-scene.yaml")
    expected = request.read_bytes()
    other = tmp_path / "ordinary"
    other.mkdir()
    ordinary = LiveEnvironment("ordinary", other / "ledger.db", settings)
    ordinary._policies()
    boundary = ordinary_policy("boundary/no-photo.yaml", settings)
    assert ordinary.base.read_bytes() == ordinary_policy("helper.base.yaml", settings)
    assert ordinary.boundary.read_bytes() == boundary

    helpers = env.boot()
    try:
        request.write_bytes(b"changed after boot")
        assert env.profiles[replay.HELPER].base_policy.read_bytes() == expected
        assert env.boundary.read_bytes() == boundary
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        # The harness marks its background download done; the scene's cut waits for it.
        (env.root / SCENE_BACKGROUND_DONE).write_bytes(b"")
        done = Mock(wraps=env._scene_background_done)
        env._scene_background_done = done
        result = env.take_back(replay.DIGEST, replay.ASSET, helpers)
        assert result.status == "complete"
        done.assert_called()
        (push,) = [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
        pushed = yaml.safe_load(Path(push[push.index("--policy") + 1]).read_bytes())
        picture = pushed["network_policies"].pop("picture")
        assert picture["endpoints"][0]["deny_rules"][0]["path"] == "/p/" + replay.ASSET
        assert pushed == yaml.safe_load(expected)
        assert env.base.read_bytes() == expected
        events = (env.root / "takeback/events.jsonl").read_text().splitlines()
        (download,) = [
            row for row in map(json.loads, events) if row["event"] == "download.none_open"
        ]
        assert download["evidence"]["core_scene_background"] is True
    finally:
        env.teardown()


def test_withdrawal_keeps_earlier_denies_and_omits_restored_photos(stack):
    env = stack.env
    helpers = env.boot()
    try:
        boot = env.base.read_bytes()
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        with closing(Ledger(env.path)) as ledger:
            for digit in ("1", "2"):
                asset = digit * 64
                ledger.grant(asset)
                rule = dict(host=env.host, port=443, method="GET", path="/p/" + digit * 22)
                revision = ledger.take_back(asset, rule=rule).revision
            ledger.restore(asset, revision)
        env.take_back(replay.DIGEST, replay.ASSET, helpers)
        (push,) = [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
        saved = Path(push[push.index("--policy") + 1])
        assert saved.stat().st_mode & 0o777 == 0o600
        pushed = yaml.safe_load(saved.read_bytes())
        picture = pushed["network_policies"].pop("picture")
        assert [r["path"] for r in picture["endpoints"][0]["deny_rules"]] == [
            "/p/" + origin + suffix for origin in ("1" * 22, replay.ASSET) for suffix in ("", "/")
        ]
        assert pushed == yaml.safe_load(boot)
        assert env.base.read_bytes() == boot
    finally:
        env.teardown()


@pytest.mark.parametrize("error", [ValueError, RuntimeError, yaml.YAMLError])
def test_a_failed_build_after_the_commit_still_cuts_with_the_boot_policy(
    stack, monkeypatch, caplog, error
):
    # The ledger can change between the dry run and the build under the lock. The deny
    # rule is an extra layer: if it cannot be built then, the boot policy (no picture
    # endpoint at all) still cuts the helpers, so a recorded withdrawal never leaves them
    # their grant.
    from services.workshop import live

    real = live.replacement_policy
    calls = []

    def flaky(*args):
        calls.append(args)
        if len(calls) > 1:
            raise error("rule.host must match the picture host")
        return real(*args)

    monkeypatch.setattr(live, "replacement_policy", flaky)
    env = stack.env
    helpers = env.boot()
    try:
        boot = env.base.read_bytes()
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        env.take_back(replay.DIGEST, replay.ASSET, helpers)
        assert len(calls) >= 2
        (push,) = [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
        pushed = Path(push[push.index("--policy") + 1])
        assert pushed.stat().st_mode & 0o777 == 0o600
        assert yaml.safe_load(pushed.read_bytes()) == yaml.safe_load(boot)
        with closing(Ledger(env.path)) as ledger:
            assert "/p/" + replay.ASSET in [r["path"] for r in ledger.list_withdrawn()]
        assert "deny rule not built" in caplog.text
    finally:
        env.teardown()


def test_the_boot_policy_is_read_once_before_the_commit(stack, monkeypatch):
    # After the commit nothing may depend on reading the boot policy file again: if it
    # were gone by then, no policy at all would be pushed to the helpers.
    from services.workshop import live

    env = stack.env
    real = live.replacement_policy
    calls = []

    def first_call_removes_the_file(*args):
        calls.append(args)
        if len(calls) == 1:
            env.base.unlink()
        return real(*args)

    helpers = env.boot()
    try:
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        monkeypatch.setattr(live, "replacement_policy", first_call_removes_the_file)
        env.take_back(replay.DIGEST, replay.ASSET, helpers)
        (push,) = [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
        pushed = yaml.safe_load(Path(push[push.index("--policy") + 1]).read_bytes())
        deny = pushed["network_policies"]["picture"]["endpoints"][0]["deny_rules"]
        assert [r["path"] for r in deny] == ["/p/" + replay.ASSET + s for s in ("", "/")]
    finally:
        env.teardown()


def test_a_base_policy_that_cannot_carry_the_rule_refuses_before_the_commit(stack):
    # The dry run builds the new photo's rule before anything is committed, so a policy
    # the post-commit build would refuse stops the take-back with the ledger untouched.
    env = stack.env
    helpers = env.boot()
    try:
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        base = yaml.safe_load(env.base.read_bytes())
        base["network_policies"]["picture"] = {"name": "picture"}
        env.base.write_text(yaml.safe_dump(base))
        with closing(Ledger(env.path)) as ledger:
            before = ledger.list_withdrawn()
        with pytest.raises(ValueError, match="without a picture rule"):
            env.take_back(replay.DIGEST, replay.ASSET, helpers)
        with closing(Ledger(env.path)) as ledger:
            assert ledger.list_withdrawn() == before
        assert not [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
    finally:
        env.teardown()


def test_an_old_rule_the_deny_cannot_carry_never_blocks_a_take_back(stack, caplog):
    # A withdrawn rule for another host (for example from before a host move) has no
    # place in this host's deny rule. It must not stop a new take-back: the policy still
    # denies every photo it can carry, and the left-out row is logged.
    env = stack.env
    helpers = env.boot()
    try:
        boot = env.base.read_bytes()
        assert env.make_card(
            replay.queue(stack), lambda _: Decision(True, "test-fixture:yes")
        ).card_bytes
        with closing(Ledger(env.path)) as ledger:
            ledger.grant("1" * 64)
            rule = dict(host="other.example", port=443, method="GET", path="/p/" + "1" * 22)
            ledger.take_back("1" * 64, rule=rule)
        env.take_back(replay.DIGEST, replay.ASSET, helpers)
        (push,) = [cmd for cmd in stack.calls() if cmd[:2] == ["policy", "set"]]
        pushed = yaml.safe_load(Path(push[push.index("--policy") + 1]).read_bytes())
        picture = pushed["network_policies"].pop("picture")
        assert [r["path"] for r in picture["endpoints"][0]["deny_rules"]] == [
            "/p/" + replay.ASSET + suffix for suffix in ("", "/")
        ]
        assert pushed == yaml.safe_load(boot)
        assert "left out 1 withdrawn rule" in caplog.text
    finally:
        env.teardown()


@pytest.mark.parametrize(
    "problem",
    [
        "extra_byte",
        "host",
        "symlink",
        "dangling",
        "directory",
        "fifo",
        "owner",
        "group",
        "world",
        "unset",
        "port",
    ],
)
def test_invalid_policy_fails_grant_before_gateway_start(stack, monkeypatch, problem):
    settings = stack.settings
    if problem == "unset":
        settings = replace(settings, background_host="")
    if problem == "port":
        # The scene policy carries the template's intake port; a worker on another port
        # must refuse it rather than boot helpers that cannot reach card intake.
        settings = replace(settings, intake_port=settings.intake_port + 1)
    start = Mock(side_effect=AssertionError("Gateway must not start"))
    errors = []

    def factory(wid, path):
        env = LiveEnvironment(wid, path, settings)
        env.gateway.start = start
        boot = env.boot

        def record_boot():
            try:
                return boot()
            except ValueError as error:
                errors.append(str(error))
                raise

        env.boot = record_boot
        return env

    with closing(Workshops(settings.config, factory, helper_count=1)) as service:
        service.create("room", None)
        service.put_picture("room", replay.PNG)
        root = service._room("room").env.root
        host = "other.example.test" if problem == "host" else stack.settings.background_host
        path = eval_policy(BASE, host, root / "core-scene.yaml")
        if problem == "extra_byte":
            path.write_bytes(path.read_bytes() + b"\n")
        elif problem in ("symlink", "dangling"):
            target = path.rename(root / "target")
            if problem == "dangling":
                target.unlink()
            path.symlink_to(target)
        elif problem in ("directory", "fifo"):
            path.unlink()
            if problem == "directory":
                path.mkdir()
            else:
                os.mkfifo(path)
        elif problem == "owner":
            real_stat = os.fstat
            inode = path.stat().st_ino

            def other_owner(fd):
                info = real_stat(fd)
                if info.st_ino == inode:
                    return os.stat_result((*info[:4], info.st_uid + 1, *info[5:]))
                return info

            monkeypatch.setattr(os, "fstat", other_owner)
        elif problem in ("group", "world"):
            path.chmod(0o620 if problem == "group" else 0o602)

        service.grant("room")
        service.wait_for_jobs("room", 5)
        assert service.receipt("room")["state"] == "failed"
        start.assert_not_called()
        stack.listen.assert_not_called()
        assert errors == ["Invalid core scene policy."]


def test_the_scene_wait_reads_the_marker_in_its_own_room(stack):
    env = stack.env
    assert not env._scene_background_done()
    (env.root / SCENE_BACKGROUND_DONE).write_bytes(b"")
    assert env._scene_background_done()


def test_a_reused_environment_drops_the_rule_when_the_request_is_gone(stack):
    env, settings = stack.env, stack.settings
    request = eval_policy(BASE, settings.background_host, env.root / "core-scene.yaml")
    env._policies()
    assert env.core_scene_background
    request.unlink()
    env._policies()
    assert not env.core_scene_background
    assert env.base.read_bytes() == ordinary_policy("helper.base.yaml", settings)
