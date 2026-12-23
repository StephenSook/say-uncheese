# Known flaky test

One CI test sometimes fails for a reason we have not found.

## The name lookup in the egress test

- **Test:** `tests/live/test_placeholder.py`, in the `openshell-egress` job of `e2e-openshell.yml`.
- **What fails:** a name lookup inside the OpenShell sandbox raises `socket.gaierror` with `[Errno -2] Name or service not known`.
- **How often:** 12 of the 98 runs that finished between December 22, 2026, 06:58 UTC and December 23, 02:53 UTC failed on the first try. All 12 failed in this test with this error: 7 on pull requests and 5 on main after a merge. Earlier on December 22, 5 of 60 runs in a row failed the same way, on unrelated changes. One change touched only docs.
- **Rerun:** 6 of those 12 runs passed when the failed job was rerun. One of them, a main run (0f55b95), failed twice and passed on the third try. Of the other 6, five were pull request runs that were not rerun, and one main run (6950abf) was being rerun when we counted.
- **What we tried:**
  - A retry inside the probe did not help. The lookup kept failing for more than 10 seconds (#171, closed).
  - The single test passed 4 of 4 times, and the full set passed 2 of 2 times (#172).
- **Cause:** not found. It may be our test setup, which gives the second local origin its address on the runner, and not OpenShell.

## What we do

1. Rerun the failed job once.
2. If it fails again, treat it as a real failure and do not merge.
