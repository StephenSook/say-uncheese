## Workshop on the VM

The browser calls `https://api.$VM_HOST`. Caddy forwards the methods and paths
in `services/api/routes.py` to `127.0.0.1:8080`. It answers browser preflight
requests for the two page origins locally. Keep the origin lists in
`Caddyfile.tmpl` and `provision.sh` in sync. Event lines flush as they arrive.

```text
Caddy -> API (uncheese-api) -> /run/say-uncheese/worker.sock
                                      |
                               worker (uncheese-gw)
                                      |
                               OpenShell and Docker
```

1. Point the API and origin names at the VM. Set `VM_HOST` to the base hostname.
2. Have the operator install `/etc/say-uncheese/credentials/requesty-api-key`
   as root, mode 0600, inside a root-only directory (0700). Keep it out of shell history.
3. Provisioning installs the OpenShell plugin (`@openclaw/openshell-sandbox`, the same
   version as OpenClaw). It downloads the npm tarball, refuses it unless its sha512, name
   and version match the pin, and runs no npm install: the tarball bundles every dependency.
   Each install gets its own folder under `/opt/say-uncheese/plugins`, and
   `/opt/say-uncheese/extensions/openshell` is a link switched with one rename. Older
   folders stay, because a running workshop's profile may still link to one.
4. Deploy as described below. Provisioning builds the live sandbox for the picture
   host. It generates the session credential on the VM only when missing.
5. Run `sudo bash deploy/check_worker.sh` on the VM. Check the infra matrix
   before running a workshop through the API host.

A release deploy requires the installed `requesty-api-key` credential so the worker can start.
Standalone provisioning installs both units. If the hosted credential is missing,
install it and start the API unit to bring up the worker too. Release deployment
restarts the worker first and waits for its socket. It checks `/status.json`
through the API before promoting the release. A health request alone bypasses the worker.

### Service boundaries

The API reads the session credential. Only the worker reads the hosted credential.
It also reads the picture admin field from a private copy of `picture.env`.
The units read separate root-owned environment files with mode 0640 under
`/etc/say-uncheese`. Provisioning regenerates these files on each deploy.

The worker creates the socket with mode 0660. A fixed post-start command sets
the socket and directory group to `uncheese-rpc`. Only the API user belongs to
that group. The worker checks the peer UID on each connection.

The picture service owns the upload directory. A filesystem access list lets
the worker place uploads there and update withdrawal markers. New uploads inherit
the picture group. The worker grants that group read access after writing.

The worker uses the picture unit's system call filter, process view and socket
families. It writes uploads and gateway state. OpenShell creates a short home
under `/tmp`. The worker shares that directory with the host so Docker can see
the gateway socket. The worker has higher limits for the gateway and helpers.

## Picture and background origins

Caddy serves `GET` and `HEAD` at `https://pictures.$VM_HOST/p/*` and
`https://backgrounds.$VM_HOST/b/*`. Send `X-Helper-Id` with each asset request.
Both hosts also serve `GET /health` and `GET /version` (the full commit SHA of
the running release, or `unknown`). Caddy returns 404 for every other route
or method, including all admin requests.

Both origins wait up to 0.5 s between 2 KiB chunks, so a
60 KB drawing takes about 15 s to download and a take-back can land while a helper
is still downloading. The background download runs on the other host as the
control that must keep going. Set `PICTURE_DELAY` and `PICTURE_CHUNK_SIZE` (or the
`BACKGROUND_` pair) in the matching file under `/etc/say-uncheese/` to change it.
Both origins shorten the pauses for large files to keep total pauses within 20 s per download.
Set `PICTURE_MAX_TRANSFER_SECONDS` or `BACKGROUND_MAX_TRANSFER_SECONDS` to change the cap (0 removes it).
After a take-back the picture origin holds each open download for 15 s, at one byte every half
second. The last byte waits for the end of the hold. A sandbox asks for its policy only every 10 s,
so without the hold a download could finish before OpenShell closes it. The origin never ends the
download itself. Set `PICTURE_HOLD_SECONDS` to change the hold (0 removes it).

### Deploy and roll back

From a clean checkout with a fresh `origin/main`, run
`VM_HOST=<host> deploy/deploy.sh <sha>`. It sends that commit's archive over IAP,
unpacks it as a read-only release under `/opt/say-uncheese/releases/<sha>`, points
`/opt/say-uncheese/app` at it, provisions, and fails unless both origins serve the
SHA. `deploy/rollback.sh` points `app` back at the previous release and checks the
same. Then run `python3 -I scripts/check_live.py https://pictures.$VM_HOST --sha <sha>`
to confirm the public route.

### Add an asset

Run these commands on the worker after provisioning. Replace the file path
with a regular file that the service user can read. The user must own
`--root`. Run each command from the installed app directory.

```sh
cd /opt/say-uncheese/app
sudo -u uncheese-picture /usr/bin/python3 -B -m services.picture put --root /opt/say-uncheese/state/picture --file /path/to/picture.png
sudo -u uncheese-background /usr/bin/python3 -B -m services.background put --root /opt/say-uncheese/state/background --file /path/to/background.png
```

By default, `put` uses `--asset-id auto` and generates an ID from 24 random bytes.
It prints `put <asset-id> <sha256>`. Keep the ID private. Anyone with it can
download the file by supplying a helper ID. For a custom ID, use at least 128
random bits and 22 to 100 characters from `[A-Za-z0-9_-]`. The command checks
length and characters. It cannot check how you chose the ID.

### Read counters

Use an SSH tunnel for admin requests. Forward the picture port with
`ssh -N -L 127.0.0.1:8090:127.0.0.1:8090 "$VM_HOST"`. Send the picture bearer
token to `http://127.0.0.1:8090/admin/<asset-id>/counters` with a GET request.
For backgrounds, use port `8092` on both ends and the background bearer token.
Never send an admin token through Caddy.

Each asset keeps rows for its first 64 helper IDs. The `other` row counts all
later helpers. A named helper called `other` appears as `id:other`.
`folded_ids` counts distinct helpers in the combined row. Above 1024 distinct
overflow IDs, the count is an estimate and `folded_ids_estimated` is true.
Request and byte totals still count every transfer. A restart clears the counters.

## Infra matrix

Deploy the release first. From your checkout, run either command over IAP.
The second command also checks the withdrawal guard.

```sh
bash deploy/run_infra_matrix.sh su-worker
bash deploy/run_infra_matrix.sh su-worker --with-guard
```

The worker runs the installed app as `uncheese-gw` with `/opt/say-uncheese/venv`.
For a local Linux checkout with Docker, OpenShell and `.venv`, replace
`su-worker` with `local`. The matrix builds the helper image and uses no model.

| Row | What must pass |
| --- | --- |
| `pins` | OpenShell matches `versions.lock`. The required security module appears in `/sys/kernel/security/lsm`. Docker and the kernel report their versions. |
| `gateway` | The gateway starts in the requested mode. |
| `policy` | The sandbox starts with `policy/helper.base.yaml`. The gateway reports `hard_requirement` for that sandbox. |
| `control_dir` | The mode of `/var/tmp` is `1777`. |
| `write_outside` | A write under `/var/tmp` fails with a permission error and leaves no file. |
| `write_inside` | A write under `/sandbox` succeeds and the same bytes come back. |
| `bindings` | With `--with-guard`, the startup log names the live guard and reports one binding per manifest selector. |
| `cleanup` | The gateway deletes the sandbox and stops. No new containers remain. |

Read the rows in the terminal or open `.run/infra-matrix/<UTC stamp>/summary.json`.
A missing row, unreadable policy or failed evidence copy fails the run.
