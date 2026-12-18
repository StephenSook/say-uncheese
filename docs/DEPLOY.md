# Publish the web front

The web front is one static build served from two hosts:

- Main site: Vercel project `say-uncheese-web` on team `ssookra-7703s-projects`, served at `https://say-uncheese-web.vercel.app`.
- Mirror: Netlify site `say-uncheese` at `https://say-uncheese.netlify.app`. It exists so the DEV post can embed the live app with `{% netlify https://say-uncheese.netlify.app %}`. Only the mirror allows framing by `https://dev.to`.

`deploy/front.toml` holds the hosts, the API origin and the mirror's monthly deploy cap. After a change, run `python -B -I scripts/gen_front_config.py` and commit `vercel.json` and `netlify.toml` with it. The page loads a local stylesheet and keeps the session token in memory.

## Release

The release runs on the owner's machine with the `vercel` and `netlify` CLIs already signed in. No deploy token is created or stored, in the repository or in GitHub.

1. Check out the commit to release. It must already be on `origin/main`. The script builds from a clean export of that commit (`git archive`), so untracked or ignored local files never reach the build.
2. Run `scripts/deploy_front.sh` (the same as `scripts/deploy_front.sh both`).

The script holds a local PID lock in `${TMPDIR:-/tmp}/say-uncheese-front.lock`. Use one machine and temporary directory for all releases. A dead owner allows a new release. The script compares HEAD with the freshly fetched `FETCH_HEAD`.

The release follows these steps.

1. Checks that the local CLIs match the pins in `versions.lock` and that the generated hosting files match `deploy/front.toml`.
2. Builds `web/dist` once with `VITE_SAY_UNCHEESE_API_ORIGIN` from `deploy/front.toml` and `SAY_UNCHEESE_BUILD_SHA` set to the commit. Both npm commands inherit only PATH and HOME plus these two settings. The build writes `front.json` and a matching `say-uncheese-build` meta tag.
3. Reads mirror deploys in pages of 100 until a short page or a record before this UTC month. A failed page stops publication. The mirror allows at most 12 production deploys per UTC calendar month; the script stops at the cap. Netlify's Free plan has a hard limit of 300 credits a month, and a production deploy costs 15.
4. Links a temporary folder to `say-uncheese-web`, checks the linked project and team IDs against the pins and verifies the project with JSON inspection, and deploys the files as Vercel prebuilt output.
5. Deploys the same files to the mirror with `--no-build`.
6. Runs `scripts/check_front.py` on both hosts: the SHA, one shared build id, the meta tag, the CSP header and the framing rule.

The release writes `web/dist/front-manifest.json` after the build. It lists the SHA-256 digest of every file except itself, sorted by relative path. Both hosts serve the manifest and `front.json` with `Cache-Control: no-store`. Run the checker from the repository root with the matching local build in `web/dist`. It compares each manifest with the local one and checks each file, including the page at both `/` and `/index.html`.

## Repair one host

Run `scripts/deploy_front.sh vercel` or `scripts/deploy_front.sh netlify` only when the other host already serves the commit. The script allows only the build id to change in the two stamped files. It checks both file lists and all digests before it copies the healthy stamps and updates the local manifest.

## Roll back

If the final check fails, the script restores the previous Netlify deploy and rolls Vercel back to its previous production deployment. Publication across the two hosts is not atomic: if a restore fails or no earlier release exists, inspect both origins.

To roll back by hand, check out the earlier commit on `main` and run the script again. Each mirror deploy counts against the monthly cap; at the cap, wait for the next UTC month.

## Before the first release

Check that the API allows requests from both page origins. Start a workshop from each host and from the DEV preview.
