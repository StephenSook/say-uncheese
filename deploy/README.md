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
