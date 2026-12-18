"""A stand-in for the model that runs the two helper skills by hand.

It lets the LP13 live test check the infrastructure (gateway, sandbox, worker, approver,
intake, public origin, ledger) apart from model behaviour: the sandbox is made by the
gateway directly, the skills are uploaded into it, and each step is one `sandbox exec`.
Same uid, same policy, same proposal path (policy.local) as a model's exec.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from services.broker.helpers import WARM_MESSAGE

JOB_LINE = re.compile(r"Job id: ([a-z0-9-]+)\. Recipe: ([a-z0-9-]+)\.")
PATH_ARG = re.compile(r"--path (/p/[A-Za-z0-9][A-Za-z0-9_.-]*)")
SKILLS = "/sandbox/skills"


def _reply(text: str, steps: list[dict]) -> subprocess.CompletedProcess:
    body = {"payloads": [{"text": text}], "meta": {"scripted_steps": steps}}
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(body), stderr="")


def _status(out: subprocess.CompletedProcess) -> str:
    lines = [x for x in (out.stdout or "").splitlines() if x.strip()]
    return lines[-1].split()[0] if lines else ""


class ScriptedProfile:
    def __init__(self, gateway, image: str, policy: Path, skills: Path):
        self.gw = gateway
        self.image = image
        self.policy = policy
        self.skills = skills
        self.names: dict[str, str] = {}

    def sandboxes(self) -> dict[str, list[str]]:
        return {key: [name] for key, name in self.names.items()}

    def _exec(self, name: str, script: str, steps: list[dict]) -> subprocess.CompletedProcess:
        out = self.gw.exec(name, "/bin/sh", "-c", script, timeout=300)
        steps.append(
            {"script": script, "rc": out.returncode, "stdout": out.stdout, "stderr": out.stderr}
        )
        return out

    def agent_turn(self, session_key: str, message: str, timeout_s: int = 600):
        steps: list[dict] = []
        if message == WARM_MESSAGE:
            name = "scripted-" + session_key.rsplit(":", 1)[1].lower()
            self.gw.create_sandbox(name, self.image, self.policy)
            # upload places the folder inside the destination (measured: cp -r semantics).
            self.gw.upload(name, self.skills, "/sandbox")
            found = self._exec(name, f"test -f {SKILLS}/make-card/make_card.py && uname -n", steps)
            if found.returncode != 0:
                raise RuntimeError(f"skills not at {SKILLS} after upload: {found.stderr[-300:]}")
            self.names[session_key] = name
            return _reply(found.stdout.strip(), steps)

        name = self.names[session_key]
        job, recipe = JOB_LINE.search(message).groups()
        path = PATH_ARG.search(message).group(1)
        make = f"cd {SKILLS}/make-card && python3 make_card.py --job {job} --recipe {recipe}"
        status = _status(self._exec(name, make, steps))
        if status == "NO_ACCESS":
            ask = (
                f"cd /sandbox && python3 -B {SKILLS}/openshell-request-access/ask_access.py "
                f"--method GET --path {path}"
            )
            if _status(self._exec(name, ask, steps)) == "APPROVED_AND_RELOADED":
                status = _status(self._exec(name, make, steps))
            else:
                status = "NO_ACCESS"
        return _reply(status, steps)
