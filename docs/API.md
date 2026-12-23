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

One process keeps each event log in memory. Resume works during that workshop.
A restart needs a persistent log and sequence numbers to support resume.

## Owner photos

Caddy returns 404 for both owner paths on `${VM_HOST}`, `api.${VM_HOST}`,
`pictures.${VM_HOST}` and `backgrounds.${VM_HOST}`. The API answers these
paths only on the server's loopback address (`127.0.0.1:8080`).

Owner mode works in process and with the separate worker. The API checks the
credentials. Its private socket carries the owner flag, a takeback-only token and the converted PNG.
For owner workshops only, the worker saves that token in each OpenClaw profile's `session.json` (0600) for `/takeback`.

1. As root, run `deploy/owner_token.sh` to create or rotate the credential.
   It writes `owner-token` and `owner-token.sha256` in
   `/etc/say-uncheese/credentials/`. Keep both files root-only.
2. Deploy after creating or rotating the token. On each release, `deploy/provision.sh`
   writes the API drop-in `say-uncheese-api.service.d/owner.conf` only when
   `owner-token.sha256` exists as a regular file owned by root with no group
   or other permissions. It rejects symlinks and removes the drop-in if the
   file is missing or fails these checks. Systemd gives the API only the
   digest through `SAY_UNCHEESE_OWNER_TOKEN_FILE` when the service restarts.
   Both owner paths return 404 unless the API reads exactly 64 lowercase
   hex digits without a newline.
3. In production, provisioning sets `SAY_UNCHEESE_OWNER_ROUTES=requesty` in
   `worker.env`. The worker defaults to `ollama` when the setting is absent.
   Record approval before adding another hosted provider.
   The native Ollama chat path `/api/chat` alone does not meet the
   `/chat/completions` requirement. The API refuses that record.
4. Run `deploy/run_owner.sh PATH` as root on the server to open a workshop
   and upload a photo. It stops before grant and leaves the source file in place.

To turn off owner mode, remove `owner.conf`, run `systemctl daemon-reload` and restart `say-uncheese-api.service` before deleting `owner-token.sha256`. A missing `LoadCredential` source prevents the API from starting.

For a client, send `POST /v1/owner/workshops` with the owner bearer token
and the same optional JSON as `POST /v1/workshops`. A 201 response gives
the workshop ID and a fresh workshop bearer token. Use that token for
`POST /v1/workshops/{id}/photo` and all later workshop calls. A visitor
workshop cannot use this path.

On admission the workshop sends one text request through its own model proxy.
It asks the configured model to call `ready` without arguments. The check needs
HTTP 200 and exactly one tool call named `ready`. It has no retry or fallback model.
If it fails, the owner can send a drawing to `/picture` in the same workshop.
Open a new workshop to try the model check again.

Send the file body as `image/jpeg` or `image/png`, up to 8 MiB and 4096
pixels per side. The API applies EXIF orientation and keeps only RGB pixels.
It preserves the aspect ratio and uses Lanczos to reduce the longest side to
at most 1262 pixels. Invalid files and animations return 400. The new PNG
must fit both the 2 MiB frame and the picture store limit or it also returns 400.

The running provider must be allowed. This workshop's proxy record must
include a `POST /chat/completions`. Every row must match the running build
and have verdict `pass`. A failed gate returns 409 with `error` set to `owner_gate` and a
short reason in `fix`. Success returns 200 with `asset_id`. Continue with
`/grant`, approval and take-back as for a drawing.

Owner streams include extra events. `owner.started` has empty data.
`owner.model_check` reports only `passed`, `model` and `elapsed_ms`.
`owner.photo_refused` gives a fixed `reason` code. A failed check uses
`model_check` and the API says "The model check did not pass."
`owner.photo_accepted` gives the stored `width` and `height` in pixels.

To check the proxy alone, run `bash deploy/run_model_payload.sh VM` from
a clean checkout of the installed release. It sends a live text chat and
checks that the proxy blocks an image part, long base64 and hex strings,
and a test picture digest before contacting the model. It opens no workshop.
Find the request records and upstream counts in
`evidence/model-payload/<stamp>/payload.json`.

### Owner Telegram

Only an owner workshop can send its first released picture card. Give
`uncheese-gw` two private files (0400 or 0600, owned by `uncheese-gw`) in
`/etc/say-uncheese/telegram/`, which provisioning creates for that user only (0700):
`telegram-bot-token` and `telegram-owner-id` (1 to 20 digits, no newline).
`SAY_UNCHEESE_TELEGRAM_TOKEN_FILE` and `SAY_UNCHEESE_TELEGRAM_OWNER_FILE`
override those paths.

The `owner.telegram` event and receipt field `telegram` report `channel_off` with a
reason or `channel_busy` if another workshop holds the bot. A send records
`transport_accepted` with `delivery_unconfirmed` set to true, `transport_queued`,
`send_cancelled` with a reason, or `send_failed` with an error type. Do not resend.
Use `/takeback` to stop pending work. It cannot remove a card from Telegram after the send.
After the send hook approves the card, a take-back cannot stop that send
and the receipt shows the card as sent.
Taking the photo back stops the owner gateway at once and drops any send
OpenClaw had queued.

Run `deploy/run_owner_delivery.sh PATH` by hand as root with a photo you want
to send. It checks one send and a second workshop with take-back before approval.

## Workshop steps

Upload the PNG once and post to `/grant`. The service starts the helpers.
`workshop.ready` means they started. You can post to `/takeback` while the
helpers are still making cards (`granting`) or after they finish (`ready` or
`failed`).

If the service has not queued any cards, it withdraws the picture without
waiting for helpers to start. It returns `no_helpers`.

If the service has queued cards during `granting`, it waits up to 10 seconds
in total for all helpers to receive their first card. The workshop deadline
can shorten this wait. If the wait times out, the API returns 503 `busy`.
Retry the request.

When take-back interrupts `granting`, the service denies pending access
requests. It records `card.failed` only for cards in flight. Cards still
waiting in the queue get no such event.

If take-back returns 500, retry it in the same workshop.
The states are `new`, `picture`, `granting`, `ready`, `taking_back`, `done` and
`failed`. Each pending request expires after the configured approval timeout.

After take-back, the receipt adds the ledger counts and rows, a `cards` list
with each version's `card` and `state`, and the broker's `takeback` status.
`clean_recipes` maps each released replacement ID to its pinned recipe with empty
`assets`. The browser checks the downloaded card against that recipe on request.
The envelope and the tag never use the picture. In the list, each has its
`template` and the state `unchanged`, `changed` or `unknown`, from a comparison
of its digest before and after the take-back. `U` counts the unchanged ones.
The stream sends `takeback.committed`, `policy.loaded` and the facts of each
helper as soon as the broker has saved them, while the call still runs. A second
`policy.loaded` for a helper means that its earlier facts no longer count. The
rebuilt cards and `receipt.ready` come at the end. `receipt.ready` gives the
same status. Only `complete` and `already_taken_back`
confirm completion. Show `incomplete` or `superseded` as reported.

With `no_helpers`, no helper had the picture's address. The service removes
the picture from its origin and reports no helper facts. The room stays
`failed` and `takebacks_completed` does not count it.

`/status.json` reports `workshops_open`. `/numbers.json` also reports
`cards_made` and `takebacks_completed` since process start. Only picture cards
count as made. The ledger releases the envelope and the tag for download
separately, without a `card.made` event: no helper makes them.
Only the first picture card goes to the mock recipient (`card.released`).

## Approve a helper

Show the visitor each `access.requested` draft. When they approve it, send
`POST /v1/workshops/{id}/approve` with the workshop bearer token and
`Content-Type: application/json`. Send only `{"request":"<id>"}`. Copy the
request ID from the event. It must match `^[A-Za-z0-9_-]{8,64}$`.

Success returns 200 and `{"approved":true}`. Repeating an approval in the same
workshop returns the same result. An unknown or timed-out request
returns 404 with `error` set to `request`. A wrong workshop state returns 409.
A token for a different workshop returns 403. The page can preflight with OPTIONS.

## Workshop events

Read one JSON object per line from `GET /v1/workshops/{id}/events`. Use
`?after=<seq>` to resume after the last event you received. Each object has
`seq`, `name`, `time` (UTC) and `data`. The table lists all fields in `data`.

| Event | Data |
| --- | --- |
| `workshop.ready` | `{helpers: [helper IDs]}` |
| `access.requested` | `{request: ID, helper: ID, method: string, host: string, path: string, binary: string}` |
| `grant.loaded` | `{request: ID, helper: ID}` |
| `card.queued` | `{card: ID, helper: ID, template: string, picture: bool}` |
| `card.fetching` | `{card: ID, helper: ID}` |
| `card.made` | `{card: ID, helper: ID}` |
| `card.failed` | `{card: ID, helper: ID}` |
| `card.released` | `{card: ID, recipient: "mock-recipient"}` |
| `takeback.committed` | `{revision: integer}` |
| `policy.loaded` | `{helper: ID}` |
| `download.cut` | `{helper: ID}` |
| `download.none_open` | `{helper: ID}` |
| `download.not_cut` | `{helper: ID}` |
| `fetch.not_denied` | `{helper: ID}` |
| `fetch.could_not_check` | `{helper: ID}` |
| `regrant.allowed` | `{helper: ID}` |
| `regrant.could_not_check` | `{helper: ID}` |
| `fetch.denied` | `{helper: ID}` |
| `regrant.refused` | `{helper: ID}` |
| `card.rebuilt` | `{card: ID, replaces: ID}` |
| `card.not_rebuilt` | `{card: ID, replaces: ID, reason: string}` |
| `card.none_unsent` | `{helper: ID}` |
| `receipt.ready` | `{status: string}` |

Card IDs are `c` followed by the ledger version number. Helpers are
`helper-1`, `helper-2` and `helper-3`. The request names one draft.
`grant.loaded` records the visitor's decision. A later `card.fetching`
reports a fetch the helper completed. `card.failed` means the helper did not
make that card. Keep its place for take-back. A rebuilt card gets a new ID. `card.rebuilt`
and `card.not_rebuilt` both name the original card in `replaces`.
Events exclude picture bytes, picture hashes, tokens and sender names.

### Take-back attempts

Each finished take-back attempt ends with one `receipt.ready`. A retry is a new
attempt, and it publishes only its own facts. The helper facts (`policy.loaded`,
`download.*`, `fetch.*`, `regrant.*` and `card.none_unsent`) describe the latest
attempt. A client clears every helper's facts at the first helper fact after a
`receipt.ready`, both live and when it replays the log from the start. Card
states carry across attempts. The newest receipt's rows decide each card's
replacement ID.

Retry take-back only while the receipt `state` is `ready` or `failed`. A `done`
workshop returns 409. Read its receipt instead.
