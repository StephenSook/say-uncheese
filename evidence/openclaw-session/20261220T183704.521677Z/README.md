# OpenClaw session of helper-1 in the saved run

`helper-1.transcript.jsonl` is OpenClaw's own session log for helper-1 in the saved run
[`evidence/core-scene/20261220T183704.521677Z`](../../core-scene/20261220T183704.521677Z).
The collector copied it from the workshop's folder on the live server before cleanup deleted it.
Cleanup deletes every helper session after a visit, so this is the only one kept.

What it shows, in order:

1. The model is `nvidia/nemotron-3-ultra-550b-a55b`, routed through Requesty.
2. The job asks helper-1 to make card-1 with the make-card skill.
3. make-card prints `NO_ACCESS`, so the helper runs the openshell-request-access skill.
4. That prints `APPROVED_AND_RELOADED` after the Allow, and the helper runs make-card again.
5. The take-back cuts the download: make-card prints `CUT` and exits with code 8.
   The helper replies `CUT` and runs nothing else.

My recording script ([`eval/run_core_scene.py`](../../../eval/run_core_scene.py)) sent the Allow
and the take-back, with the same requests the buttons on the page send. The model wrote each tool call itself. Its job
text and [`AGENTS.md`](../../../openclaw/profile/AGENTS.md) name the exact commands it may run.

Lines 20 and 21 are the tool call and result that the saved run's `records.json` cites as
`transcript.jsonl:20` and `transcript.jsonl:21` (tool call id `chatcmpl-tool-99d6e9e85aa4b3a1`).
`tests/evidence/test_openclaw_session.py` checks that they match.

One change: the per-visit picture path appeared 3 times, and each one is replaced with
`/p/REDACTED-picture-path`. Nothing else was changed.

| file | SHA-256 |
|---|---|
| original copy from the server | `284e04f052fdff073e6fc440bb60bd4aeade392e5b7f9a06a06b00b557504b53` |
| this file, after the change | `fccd7ee55c6060c05ed8c62f22f0396cb02610b3b96db71a77f06477f21493f4` |
