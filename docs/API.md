# Workshop API

Keep the API behind Caddy. Set these limits in the Caddy server options.

```caddyfile
servers {
    timeouts {
        read_header 5s
        read_body 20s
    }
    max_header_size 16KB
}
```

The API returns a JSON 400 if it cannot read the body within 20 seconds.
When all 64 request threads are busy, it returns 503 with `Retry-After`.

The service must keep the event log and sequence numbers to support resume after a restart.
