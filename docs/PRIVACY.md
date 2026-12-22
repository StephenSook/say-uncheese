# Privacy

Say Uncheese is a holiday card workshop. You draw a picture, AI helpers make cards with it, and you can take the picture back. Cards that have not gone out come back without it.

This page covers the website (say-uncheese-web.vercel.app and its mirror say-uncheese.netlify.app), the iPhone app and the Android app. Last changed: 2026-12-23.

## The short version

- No account. No sign in. No ads. No analytics. No tracking.
- You send one thing: your drawing.
- Your drawing is deleted when you take it back, or when your workshop ends (30 minutes at most).
- The AI models never get your drawing. They get task text and random IDs.
- After a take back, the server keeps records that prove the take back worked. They do not contain your drawing. We delete them by 2027-01-31.

## What you send

| What | When | Where it goes |
|---|---|---|
| Your drawing (a PNG image, 2 MiB at most) | When you tap to send it | Our server on Google Cloud |
| Your choices (allow, take back) | When you tap them | Our server on Google Cloud |
| Normal web traffic (your IP address, browser type) | Every visit | The hosts below. See "IP addresses". |

The apps do not ask for your camera, contacts, location or photo library. Outside owner mode (below), you can only draw.

## Who handles it

| Who | What they get | Why |
|---|---|---|
| Google Cloud (our server, United States) | Your drawing, your choices, the cards | It runs the workshop |
| Vercel and Netlify | Normal web traffic for the website pages | They serve the website |
| OpenClaw helpers, running on our server inside NVIDIA OpenShell sandboxes | The random web address of your drawing | They fetch it to make the cards |
| Requesty (a model router), then NVIDIA Nemotron models hosted by Fireworks AI, Nebius or DeepInfra | Task text, random IDs, the random web address of your drawing | The helpers use these models to plan the cards |

A check on our server reads every model request before it leaves. It refuses a request that carries image data, long encoded data or your drawing's fingerprint. So the models never get your drawing itself.

We do not sell or share your data with anyone else.

## How long we keep it

| What | How long |
|---|---|
| Your drawing | Until you take it back, or until your workshop ends (30 minutes at most), whichever comes first |
| Cards that have not gone out | Until your workshop ends |
| Workshop state in your browser | Until you close the tab (session storage) |
| Workshop state in the apps | Until you close the app or the workshop ends |
| Proof of a take back (see below) | Until 2027-01-31 |

### What stays after a take back

When a take back finishes, the server keeps a folder of proof that it worked. The folder holds random IDs, times, your drawing's fingerprint (a SHA-256 hash, which cannot be turned back into the picture), the sandbox policy decisions, the helpers' logs (their replies and tool calls) and the model request log (sizes and fingerprints). It does not hold your drawing. We keep it to show the take back worked, and we delete it by 2027-01-31.

If you leave a workshop without a take back, the server deletes its whole folder when the workshop ends.

## Cards that already went out

Taking your drawing back stops every card that has not gone out. It cannot reach a card that already left: a card you saved or shared, or a card the owner received in Telegram. That is the point of the receipt. It shows what came back and what had already gone.

## IP addresses

Our app does not save your IP address: it turns off its request logs, and the web server in front of it keeps no access log. That web server's error log can record an address when a connection fails. Google Cloud, Vercel and Netlify see your IP address to deliver the pages. They may keep connection logs under their own privacy policies.

## Owner mode

Owner mode is for the person whose photo is on the card. It needs an owner key that we issue, and it is not open on the public server. If you use it, the first card goes to your own Telegram chat, and Telegram's privacy policy applies to that message.

## Children

Say Uncheese is not made for children under 13.

## Questions and changes

Open an issue at https://github.com/StephenSook/say-uncheese/issues. If this page changes, the date at the top changes, and the old versions stay in the repository history.
