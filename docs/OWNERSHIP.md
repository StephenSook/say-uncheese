# Who can use a workshop?

Opening a workshop gives the page a random workshop ID and a signed visitor token.
The ID selects the workshop. The token gives its holder access to that workshop.
There is no login.

The page saves the workshop ID and token in the tab's `sessionStorage` when
the browser allows it. On reload, the page restores both from a valid visit
saved for the same origin. If the browser blocks storage, the page keeps
them in memory only and loses them on reload.

Send the token in the `Authorization` header as `Bearer <token>`.
Never put it in a URL or a log. The page uses no cookie because a browser
can block third-party cookies inside the DEV iframe.

## Check each request

Check the workshop ID that owns the requested data before reading or changing it.
Use the visitor check for events, receipts, card downloads, take-back, picture
uploads, grants and approvals. Look up the pending request only in the checked
workshop. Each approval applies once to the draft the visitor saw.
Set `Cache-Control: private, no-store` on private responses, including errors.

| Result | Meaning |
| --- | --- |
| 200 | The token covers this workshop and the required role. |
| 401 | The bearer header is missing or malformed, the signature failed, the token expired, or its workshop ended. |
| 403 | The token is valid but it belongs to another workshop or lacks the required role. |

Only the project owner should receive an owner token. Keep issuance on the server.
Check owner mode with `need="owner"`. An owner token also passes visitor checks
for its own workshop. A visitor token cannot enable owner mode.

## When access ends

Each token expires 30 minutes after issue by default. Requests at the expiry
time already fail. Calling `close(workshop_id)` ends access for both roles
immediately. Other workshops stay open. The running service does not call
`close` yet, so in the live workshop a token ends at its expiry.

Use the same `Sessions` instance for every check and close. It remembers closed
IDs in memory. Another worker or a restart with the same key can accept an
unexpired token again. Share the closed IDs across workers and restarts before
using that setup.

## What the token proves

The server signs the role, workshop ID, issue time and expiry time.
Anyone who copies a valid token can use it until access ends.
The signature does not identify the person, prove they own the picture,
or show that they agreed to a specific action.
