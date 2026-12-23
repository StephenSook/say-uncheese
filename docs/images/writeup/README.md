# Write-up images

These are the pictures in the DEV post and the README. Each one is either a crop of the live site or a diagram whose words come from the shipped code. None of them comes from an image model.

How they were made: Playwright captured the live pages at 2x, and an HTML page in the app's own fonts and colours (Protest Riot, Shantell Sans, `design/tokens.json`) laid the crops and words out at 1200 px wide, rendered at 2x. Made 2026-12-23 03:57 UTC.

| File | Pixels | Bytes | Kind | Caption | Source |
| --- | --- | --- | --- | --- | --- |
| [`moment.png`](moment.png) | 2400 x 1938 | 1,145,941 | board of real captures | Three helpers ask first, I hold one button, and the cards that had not gone out come back rebuilt without me. | Crops of say-uncheese-web.vercel.app captured 2026-12-22 (request, progress and after-take-back screens). The face on the cards is a drawing. |
| [`loop.png`](loop.png) | 2400 x 1430 | 308,006 | diagram | One ask, one yes, one take-back: from a helper's request to a receipt you can check. | Words from openclaw/skills, services/broker/grants.py, services/broker/takeback.py, sandbox/card-worker and services/card_intake. |
| [`openshell.png`](openshell.png) | 2400 x 1854 | 458,595 | diagram | OpenShell enforces each step. My code asks for the rule, approves it after Allow, sends the take-back and checks the result. | The 'Who does each part' table in README.md, with names from policy/helper.base.yaml, services/broker, services/guard and services/evidence/collector.py. |
| [`proof.png`](proof.png) | 2400 x 1484 | 630,316 | board of real captures | With the new policy, 48,905 of 996,302 bytes arrived before OpenShell closed the download. Held back, all of it arrived. | Crops of say-uncheese-web.vercel.app/judge captured 2026-12-22, showing run 20261220T183704.521677Z. |
| [`cover.png`](cover.png) | 2000 x 840 | 336,140 | board of real captures | Say Uncheese: the rebuilt cards after a take-back. | Crop of the live after-take-back screen, 2026-12-22. |

The same captions are in [`captions.json`](captions.json).
