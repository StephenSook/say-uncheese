# Publish the web front

One static build serves both hosts.

- Vercel serves the main site at `https://say-uncheese-web.vercel.app`. The project is `say-uncheese-web` on team `ssookra-7703s-projects`.
- Netlify serves the mirror at `https://say-uncheese.netlify.app`. Only the mirror allows framing by `https://dev.to`. Use `{% netlify https://say-uncheese.netlify.app %}` in the DEV post.

`deploy/front.toml` holds the host names, Vercel IDs, Netlify site ID, API origin and mirror cap. After a change, run `python -B -I scripts/gen_front_config.py`. Commit the generated `vercel.json` and `netlify.toml` with the change.

## Before the first release

Use the signed-in CLIs pinned in `versions.lock`. Check that the API allows both page origins.

**NOT VERIFIED on live deployments.** Confirm these assumptions on the first release.

- `vercel inspect <alias-or-url> --scope <team> --json` returns a non-empty string in `id` or, as a fallback, `uid`. It returns the deployment URL in `url`.
- Vercel deploy prints a unique HTTPS deployment URL. The script inspects that URL to get this run's ID. Netlify deploy with `--json` returns `deploy_id`.
- A successful lookup returns JSON `null` for an empty Vercel alias or `published_deploy: null` for an empty Netlify site.

If a host has no previous deployment, use `scripts/deploy_front.sh both --first-release`. The script warns that it cannot restore that host. A failed lookup or malformed reply still stops publication. If an empty alias produces a CLI error, stop and confirm the provider's response before changing the check.

After publication, start a workshop from each host and from the DEV preview.

## Release

1. Check out the commit to release. It must be on the freshly fetched main branch.
2. Run `scripts/deploy_front.sh` or `scripts/deploy_front.sh both`.

Run releases from the same account on one machine. The lock at `$HOME/.cache/say-uncheese/front.lock` covers all temporary directories. The script clears a dead owner's lock. If the PID file is missing or empty, another run can start only after the folder is over 60 seconds old. Use the printed cleanup command only after confirming that no release is active.

The script checks HEAD against `FETCH_HEAD` and exports that commit with `git archive`. It checks CLI versions and generated files. Build isolation gives only `HOME` and the npm cache (`npm_config_cache`) private temporary paths and is not a sandbox. Each npm command also receives `PATH`, `VITE_SAY_UNCHEESE_API_ORIGIN` from the config and `SAY_UNCHEESE_BUILD_SHA`. The approval timeout uses the build default.

The script checks the Netlify site name and ID on every lookup. Before publishing, it reads Netlify's `published_deploy.id` and inspects the Vercel production alias. For a mirror publish it counts ready production deploys in the current UTC month. It reads pages of 100 until a short page or a record before this month. A failed page stops publication. The cap is 30 production deploys per UTC calendar month. A mirror deploy costs 15 Netlify credits, so the cap allows at most 450 credits of deploys a month. On 2026-12-21 the team's billing page showed 195.4 credits used in the current period and more than 3,000 credits available, with no payment method on file, so the Free plan cannot charge. Netlify counts credits per team and per billing period, which runs from the 5th of each month, not per site and calendar month. The cap is a stop for a release loop, not an exact credit count.

Before linking, the script checks the existing Vercel project ID, name and owner. It then checks the linked project and organization IDs against the pins. It sends prebuilt output to Vercel and the same files to Netlify with `--no-build`.

## Check the files

The release writes `web/dist/front-manifest.json` after the build. It lists the SHA-256 digest of every file except itself, sorted by relative path. Both hosting configs set `Cache-Control: no-store` for the manifest and `front.json`.

`scripts/check_front.py` needs the matching local build in `web/dist`. It compares each manifest with the local one and checks each file, including the page at both `/` and `/index.html`. It checks the commit, shared build ID, HTML meta tag and framing policy.

## Repair one host

Run `scripts/deploy_front.sh vercel` or `scripts/deploy_front.sh netlify` only when the other host already serves the commit. Only the build ID may differ in the two stamped files. The script checks both file lists and all digests before copying the healthy stamps and updating the local manifest.

## Roll back

A failed publish or public check triggers recovery and a nonzero exit. The script checks each attempted host against this run's deployment ID. It leaves a host alone if the ID is unknown, the host moved or there is nothing to restore. It checks the production pointer again after each restore and reports each host's deployment IDs. `before` is the previous ID, `created` is the ID from this run and `now` is the last observed ID. `none` means no deployment or no attempt. `unknown` means the script could not confirm the ID.

Publication across hosts is not atomic. An outside release can still change a pointer between a lookup and a restore. Inspect both origins after a failure. To republish an earlier commit on main, check it out and run the script again. The mirror cap still applies.
