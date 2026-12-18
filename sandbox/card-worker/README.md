# Card worker

The worker gets the job plan from the host. It reads a picture only if
the plan names one and the recipe accepts photos. It sends the host
its kernel hostname in `X-Sandbox-Id` on both the plan request and the upload.
The host uses the existing Python renderer to make the card.

## Why static Rust?

SP03 measured how OpenShell 0.1.12 ran a helper sandbox. Every process had
user ID 1000 and `no_new_privs` set. The worker could not switch to a
separate user. OpenShell granted network access by binary path. The helper
could start that binary with any arguments and environment it chose.

A static Rust binary lets the policy grant access to one fixed program.
It needs no script interpreter or shared libraries from the sandbox.
The helper can supply only a job ID and a recipe ID. The worker gets both
server addresses from the root-owned `/etc/say-uncheese/worker.json`.
Both clients ignore proxies and refuse redirects.

On Linux the worker sets `PR_SET_DUMPABLE` to zero before it checks the
arguments. This blocks memory dumps and restricts access to its memory.
The worker stops if it sees a tracer or cannot read the kernel checks.
Set `expected_seccomp_filters` in the image configuration to the sandbox's
normal `Seccomp_filters` count from `/proc/self/status`. A mismatch stops
the worker before it contacts either server.

The worker writes no picture to disk. It refuses a picture without a
`Content-Length` or with a short body. After the POST it overwrites
its picture buffer with zeros. This is a best effort. The HTTP and TLS
libraries may hold other copies.

## Intake on the gateway host

Set `intake_base` to `http://host.openshell.internal:<port>`.
Use a decimal port from 1 to 65535. A single trailing slash is optional.
Remove `intake_ca` from existing settings. The worker rejects unknown fields
with `CONFIG_UNSAFE`.

The plan and upload travel over plain HTTP so OpenShell can inspect them.
On this host and port, allow only the worker binary to make these requests.

- `GET /intake/*/plan`
- `POST /intake/*`

Keep REST inspection on. The worker relies on the sandbox to block raw
sockets and tracing. An extra seccomp filter changes the count and stops
the worker before it sends a request.

## Picture server

Set `picture_base` to an HTTPS origin such as `https://pictures.example`.
Set `picture_ca` to `/run/openshell-supervisor-ca/material/ca.crt` for
OpenShell inspection. The picture client trusts only this certificate.

Use an absolute path to a regular file. The worker rejects symlinks and files
that allow group or world writes. Root or the worker's effective user must
own the picture file. It must contain exactly one PEM certificate, must
fit in 64 KiB and must contain no `PRIVATE KEY` marker. The sandbox must
protect the file contents and parent directory from changes by the helper.

OpenShell creates a new CA for each sandbox. The worker and helper share
the user ID that owns the CA, so they rely on Landlock to block writes.
Unless root owns the CA, the worker tries to create a file in its folder.
Only `EACCES`, `EPERM` or `EROFS` lets the worker continue. Otherwise it
removes any file it created and returns `CONFIG_UNSAFE`. The probe checks
whether the worker can create a file there at that moment. It cannot
rule out edits to the existing CA.

## Local checks

Run `cargo test --offline` for the default build. The tests use connected
Unix socket pairs to test HTTP intake and HTTPS pictures without binding ports.
Run `cargo test --offline --all-features` to also test HTTP pictures and
intake at `http://127.0.0.1:<port>`.
Keep `insecure-http-for-tests` off in the sandbox image. On systems without
the Linux seal, the binary returns `SEAL_FAILED`. The flow tests call
the library with a temporary settings file.
