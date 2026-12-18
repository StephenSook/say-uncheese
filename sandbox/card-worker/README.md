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
It uses HTTPS, ignores proxies and refuses redirects.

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

## TLS certificates

The worker requires both paths in the settings file. Each HTTPS client
uses only the certificates from its own file.

| Setting | Used for | File in the sandbox |
| --- | --- | --- |
| `picture_ca` | Picture GET through OpenShell inspection | `/run/openshell-supervisor-ca/material/ca.crt` |
| `intake_ca` | Plan GET and card POST directly to intake | `/etc/say-uncheese/intake-ca.crt` |

Use absolute paths to regular files. The worker rejects symlinks and files
that allow group or world writes. Root or the worker's effective user must
own the picture file. It must contain exactly one PEM certificate, must
fit in 64 KiB and must contain no `PRIVATE KEY` marker. The sandbox must
protect the file contents and parent directory from changes by the helper.

Set the intake route to `tls: skip` so TLS ends at intake. The intake file
must have the same owner as the settings file and contain at least one
usable PEM certificate. Its size limit is 1 MiB. Replace the old
`ca_bundle` setting with both paths. The worker rejects unknown fields.

## Local checks

Run `cargo test --offline` for the default build. The tests use connected
Unix socket pairs to run TLS handshakes without binding ports. Run
`cargo test --offline --all-features` to include plain HTTP tests.
Keep `insecure-http-for-tests` off in the sandbox image. On systems without
the Linux seal, the binary returns `SEAL_FAILED`. The flow tests call
the library with a temporary settings file.
