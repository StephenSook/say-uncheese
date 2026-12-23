# Privacy

Say Uncheese is a holiday card workshop. You draw a picture, and AI helpers make cards with it. You can take the picture back. Cards that were not released yet stop, and the workshop tries to remake them without your picture. The receipt shows which ones it remade.

This page covers the website (say-uncheese-web.vercel.app and its mirror say-uncheese.netlify.app), the iPhone app and the Android app. Last changed: 2026-12-23.

## The short version

- No account and no sign in.
- No ads, no analytics tools and no advertising trackers.
- You send your drawing and your choices. The app also sends a temporary workshop ID and access token.
- Your access to a workshop ends after 30 minutes at most. A completed take back deletes your drawing. Otherwise the server deletes it when it cleans up the workshop.
- The AI models work with text. They get task instructions, job IDs and the random path to your drawing. A separate program on our server handles the picture itself.
- After a take back, the server keeps records that show it worked. We delete them from the server by hand by 2027-01-31.

## What you send

| What | When | Where it goes |
|---|---|---|
| Your drawing (a PNG image, 2 MiB at most). The apps also offer a sample doodle. | When you tap Make cards | Our workshop server on Google Cloud |
| Your choices (allow, take back) | When you tap them | Our workshop server |
| A temporary workshop ID and access token | With each workshop request | Our workshop server |
| Connection information (your IP address, browser or app information) | When you visit or use the workshop | The website host you visit and our workshop server. See "IP addresses". |
| A sender name, only if a client sends one (40 characters at most). Our website and apps do not send one. | When a workshop opens | Our workshop server. It stays in the server's memory for that workshop and comes back on the receipt. It is not sent to the AI models and not written to the kept records. |

The apps do not ask for your camera, contacts, location or photo library. Outside owner mode (below), the apps let you draw or use the sample doodle. They do not offer a photo picker.

While a workshop runs, the app asks the server for news by itself. Our server counts open workshops, cards made and completed take backs, and it shows those totals in public. The totals do not identify you.

## Who handles it

| Who | What they get | Why |
|---|---|---|
| Google Cloud (our workshop server, United States) | Your drawing, your choices, the cards | It runs the workshop |
| Vercel or Netlify (the website host you visit) | Connection information for the website pages | They serve the website. The apps do not use them. |
| OpenClaw helpers, running on our server inside NVIDIA OpenShell sandboxes | The random path to your drawing | They plan the cards. After you allow access, a separate card program on our server fetches the drawing and makes the cards. |
| Requesty (a model router), then NVIDIA Nemotron models hosted by Fireworks AI, Nebius or DeepInfra | Task instructions, card designs, job IDs and the random path to your drawing | The helpers use these models to plan the cards and write greetings. If one provider fails, the request can go to the next one. |
| Telegram (owner mode only) | The first finished card from the owner workshop, and messages you send the bot | See "Owner mode" |

We designed the workshop so that the card program handles your drawing and the models work only with text. A check on our server also reads every model request before it leaves. It blocks recognized image fields, long runs of encoded data and your drawing's SHA-256 fingerprint.

We do not sell your information. We send it only to the services in this table.

## How long we keep it

| What | How long |
|---|---|
| Access to your workshop | 30 minutes at most |
| Your drawing (the original) | Until a completed take back, or until the server cleans up the workshop. Cleanup can take longer if a step fails and runs again. |
| Cards not yet released | They stop when a take back starts. Temporary card files are deleted when the workshop is cleaned up. |
| Cards already released | They stay reachable in your workshop until cleanup. See "Cards that already went out". |
| Workshop state in your browser | In the tab's session storage, until you close the tab. The site clears it sooner when the server says the session ended. |
| Workshop state in the apps | In memory. The apps clear it when they learn the session ended, and some of it can stay in memory until the app closes. A saved owner key stays on the device until you remove it. |
| Proof of a completed take back (see below) | Until 2027-01-31 |

### What stays after a take back

When a take back completes, the server keeps a folder of proof that it worked. The folder holds:

- random IDs and times
- your drawing's SHA-256 fingerprint, which lets us check whether another file is an exact match
- the sandbox policy decisions and your allow decisions
- the helpers' logs: transcripts, replies, tool calls and command output, plus the sandbox and supervisor logs
- the model request log: times, sizes, fingerprints, which model answered, and whether the check allowed each request

The original drawing is stored apart from this folder, and the completed take back deletes it. Temporary card files that show your drawing can stay in the workshop folder until cleanup deletes them. The picture service can keep a note that the picture was deleted.

We keep the folder to show that the take back worked. We will delete these folders from the server by hand by 2027-01-31. A daily reminder starts on 2027-01-15 so that this step is not missed.

If you leave without a take back, the server deletes the workshop folder when cleanup finishes.

## Cards that already went out

Taking your drawing back stops the cards that use it and were not released yet. Cards made without your drawing stay the same. A take back cannot reach a card that was already released: one someone saved or shared, or one the owner got in Telegram. The receipt shows which cards were released before the take back and which ones the workshop remade. It cannot tell whether someone saved a released card.

## IP addresses

Our workshop server does not write your IP address to its normal request logs. The app turns its request logs off, and the web server in front of it keeps no access log. Server error logs can contain connection information, including IP addresses. The website host you visit (Vercel or Netlify) and Google Cloud receive your IP address to deliver pages and answers. They may keep connection logs under their own privacy policies.

## Owner mode

Owner mode is for the person whose photo is on the card. Only choose a photo you have the right to use. Owner mode needs an owner key that we issue, and it is not open on the public server.

- You choose one photo with your phone's photo picker. The app does not get access to your whole photo library.
- On iPhone, the app makes a new JPEG, at most 1,024 pixels on its longest side, without copying the original metadata. On Android, the app sends the JPEG or PNG file you chose, which can include its metadata. The server removes the metadata and makes a new picture. The server accepts owner photos up to 8 MiB.
- The photo then goes through the same workshop, take back and cleanup steps as a drawing.
- The owner key stays on the device until you remove it: in the iPhone Keychain, or encrypted on Android.
- We try to send the first finished card from the owner workshop to the Telegram chat set up for the owner. That is usually your photo card. If the photo check fails and you draw instead in the same workshop, that card can show your drawing. Delivery is not guaranteed. The owner can also send /takeback to the bot. When Telegram gets a card or a message, Telegram's privacy policy applies to it.

## Children

Say Uncheese is not made for children under 13. The app does not ask for age.

## Questions and changes

Open an issue at https://github.com/StephenSook/say-uncheese/issues. Issues are public, so do not post your drawing, photo, owner key or workshop token there. The date at the top shows when this page last changed. You can see earlier versions in the repository's file history.
