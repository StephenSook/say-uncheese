## Picture and background origins

Caddy serves `GET` and `HEAD` at `https://pictures.$VM_HOST/p/*` and
`https://backgrounds.$VM_HOST/b/*`. Send `X-Helper-Id` with each asset request.
Both hosts also serve `GET /health`. Caddy returns 404 for every other route
or method, including all admin requests.

Use an SSH tunnel for admin requests. Forward the picture port with
`ssh -N -L 127.0.0.1:8090:127.0.0.1:8090 "$VM_HOST"`. Send the picture bearer
token to `http://127.0.0.1:8090/admin/<asset-id>/counters` with a GET request.
For backgrounds, use port `8092` on both ends and the background bearer token.
Never send an admin token through Caddy.
