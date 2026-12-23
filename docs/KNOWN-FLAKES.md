# Known flaky test

One CI test sometimes fails for a reason we have not found.

## The name lookup in the egress test

- **Test:** `tests/live/test_placeholder.py`, in the `openshell-egress` job of `e2e-openshell.yml`.
- **What fails:** a name lookup inside the OpenShell sandbox raises `socket.gaierror` with `[Errno -2] Name or service not known`.
- **How often:** 5 of 60 runs in a row on December 22, 2026, on unrelated changes. One change touched only docs.
- **Rerun:** each time, a rerun of the failed job passed.
- **What we tried:**
  - A retry inside the probe did not help. The lookup kept failing for more than 10 seconds (#171, closed).
  - The single test passed 4 of 4 times, and the full set passed 2 of 2 times (#172).
- **Cause:** not found. It may be our test setup, which gives the second local origin its address on the runner, and not OpenShell.

## What we do

1. Rerun the failed job once.
2. If it fails again, treat it as a real failure and do not merge.
