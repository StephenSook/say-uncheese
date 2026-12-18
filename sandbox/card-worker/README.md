# Card worker

The worker gets the job plan from the host. If the plan names a picture,
the worker reads it into memory and sends it to the host in one request.
The host uses the existing Python renderer to make the card.

## Why static Rust?

SP03 measured how OpenShell 0.1.12 ran a helper sandbox. Every process had
user ID 1000 and `no_new_privs` set. The worker could not switch to a
separate user. OpenShell granted network access by binary path. The helper
could start that binary with any arguments and environment it chose.

A static Rust binary lets the policy grant access to one fixed program.
It needs no script interpreter or shared libraries from the sandbox.
The helper can supply only a job ID and a recipe ID. The worker gets both
server addresses from a root-owned file. It ignores proxies and refuses
redirects.

On Linux the worker sets `PR_SET_DUMPABLE` to zero before it checks the
arguments. This blocks memory dumps and restricts access to its memory.
If the seal fails, the worker stops. It writes no picture to disk.
It drops a cut download without sending it. After the POST it overwrites
its picture buffer with zeros. This is a best effort. The HTTP and TLS
libraries may hold other copies.

## Local checks

Run `cargo test --offline` on a machine that permits loopback listeners.
The HTTP tests use temporary ports on `127.0.0.1`. On systems without
the Linux seal, the binary returns `SEAL_FAILED`. The flow tests call
the library with a temporary settings file.
