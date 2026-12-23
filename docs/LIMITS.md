# Service limits through judging

The live site must keep working until the winners are announced on January 7, 2027. This table lists each outside service on the visitor's path, the limit that matters until then, what stops if the limit is reached, and the date by which I act. `scripts/check_limits_table.py` fails if a row is missing, a cell is empty, or a fix-by date is after January 7, 2027.

| Service | Used for | Limit through Jan 7 | What stops | Fix-by | How I check |
| --- | --- | --- | --- | --- | --- |
| Google Cloud | The worker VM (e2-standard-4, 50 GB disk) and its reserved IP | A paid account with a $75 budget that sends alerts at 50%, 90% and 100%. A budget does not stop spending. | Nothing stops at the budget. If the account were disabled, the API and every workshop would go down. | 2026-12-31 | Read the month-to-date cost on that date and compare the projection with the budget. |
| Requesty | Routes the helpers' model calls to NVIDIA Nemotron | A prepaid balance. One visit cost about $0.04 over 15 measured visits on December 22 and 23, 2026. | The helpers' model calls fail, so a visit cannot make cards. | 2027-01-06 | Read the balance on the billing page every day. Top up before it falls under $5. |
| Vercel | The main site | Pro plan. The site is static files. | Nothing at this traffic. | None needed: static files on a paid plan. | The live probe workflow loads the site. |
| Netlify | The mirror site | Free plan with 300 credits a month. Each production deploy spends credits. | The mirror pauses until the next month. The main site is not affected. | None needed: the release script caps production deploys per UTC month (scripts/netlify_deploy_budget.py). | The release script counts this month's production deploys before it publishes. |
| sslip.io | The API host name (api.34-139-149-224.sslip.io) | A free name service with no account. It states no limit. | The API name stops resolving, and the site cannot reach the API. | None needed: no account or quota to run out. I accept the risk that the service goes down. | The live probe workflow calls the API by this name. |
| Let's Encrypt through Caddy | The API's TLS certificate | Caddy gets and renews the certificate itself (deploy/Caddyfile.tmpl sets no manual TLS). | Browsers refuse the API if the certificate expires. | None needed: Caddy renews it before it expires. | The live probe workflow uses HTTPS, so an expired certificate fails it. |
| GitHub Actions | CI and the live probe schedule | Free for a public repository. GitHub turns off scheduled workflows after 60 days with no repository activity. | The live probe stops running. | None needed: 60 days after the last commit is after January 7, 2027. | Check the age of the newest scheduled run. |

No service here is kept awake by a scheduled request. The worker is a paid VM that does not sleep, and the live probe only checks it.
