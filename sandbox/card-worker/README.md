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

The image installs two static Rust programs under
`/usr/local/libexec/say-uncheese/`. Root owns both. Each clears its
environment and reads the root-owned `/etc/say-uncheese/worker.json`.
Both check for a tracer and compare `Seccomp_filters` in `/proc/self/status`
with `expected_seccomp_filters`. Set it to the normal sandbox count.

1. The helper calls `card-worker` (0755) with a job ID and a recipe ID.
   This launcher opens two intake connections and tries the picture server.
   It sends no HTTP requests. It passes the plan socket on fd 3, the upload
   socket on fd 4 and the picture socket on fd 5 if available.
2. The launcher runs `card-sealed` (0711) with an empty environment. The
   renderer starts with sealed memory and sets `PR_SET_DUMPABLE` to zero
   again. It reads the plan before sending anything on the picture socket.
   It uses the picture connection or reports its failure only if needed.

OpenShell 0.1.12 needed to read the caller's memory for DNS and connect.
It checked the binary path at connect time. The connections still worked
after exec. A memory handle opened before sealing could still read that
process's memory after sealing. This is why only the renderer handles
picture bytes.

Each request uses HTTP/1.0 with `Connection: close`. The renderer ignores
proxies and refuses redirects and transfer encodings. Each exchange has
one deadline of `timeout_seconds`, including any TLS handshake.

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
On this host and port, grant the launcher path access for these requests.

- `GET /intake/*/plan`
- `POST /intake/*`

Keep REST inspection on. The worker relies on the sandbox to block raw
sockets and tracing. An extra seccomp filter changes the count and stops
the worker before it sends a request.

The launcher is dumpable between its connects and its exec into
`card-sealed`. It also relies on the sandbox refusing `pidfd_open`,
`pidfd_getfd`, `process_vm_readv` and `process_vm_writev`, which would
otherwise let a same-uid process copy an admitted socket or read memory in
that window. OpenShell 0.1.12 refuses all four, and `pidfd_send_signal` too
(measured). `tests/live/test_sandbox_syscalls.py` fails if that changes, and
its control shows the hole on the same image with no filter. Its
`/proc/1/mem` check also holds by plain file ownership, since pid 1 in the
sandbox is not the helper.

## Picture server

Set `picture_base` to an HTTPS origin such as `https://pictures.example`.
Set `picture_ca` to `/run/openshell-supervisor-ca/material/ca.crt` for
OpenShell inspection. The picture client trusts only this certificate.

Use an absolute path to a regular file. The worker rejects symlinks and files
that allow group or world writes. Root or the worker's effective user must
own the CA file. It must contain exactly one PEM certificate, must
fit in 64 KiB and must contain no `PRIVATE KEY` marker. The sandbox must
protect the file contents and parent directory from changes by the helper.

Unless root owns the CA, its folder must have the same owner and the owner
write bit set. The probe checks only file creation in that folder. It must
fail with `EACCES`, `EPERM` or `EROFS`. The worker relies on OpenShell's
read-only Landlock rule for the whole CA hierarchy. SP08 measured denials
for create, append, rename and unlink. The worker does not probe a
parent-directory rename.

## Local checks

Run `cargo test --offline` for the default build. The tests use connected
Unix socket pairs to test HTTP intake and HTTPS pictures without binding ports.
Run `cargo test --offline --all-features` to also test HTTP pictures and
intake at `http://127.0.0.1:<port>`. On Linux the launcher test uses
loopback ports. Only this test feature enables `--test-config` and the
launcher's `--test-exec` override.
Keep `insecure-http-for-tests` off in the sandbox image. On systems without
the Linux seal, each binary returns `SEAL_FAILED`. The flow tests call
the library with a temporary settings file.
