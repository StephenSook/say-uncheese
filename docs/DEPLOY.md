# Publish the web front

## Set up once

1. Check the production alias for Vercel project `say-uncheese-web` on team `ssookra-7703s-projects`. The expected URL is `https://say-uncheese-web.vercel.app`.
2. Check that Netlify site `say-uncheese` serves `https://say-uncheese.netlify.app`. Only the mirror permits framing by `https://dev.to`.
3. Turn off automatic Git deploys on both hosts. Use this workflow as the only publisher.
4. Restrict the GitHub `production` environment to the trusted workflow branch. Add the release owner as a required reviewer. Allow self-review if the owner also dispatches.
5. Set these environment secrets in GitHub. Never put their values in the repository.

| Host | Secret names |
| --- | --- |
| Vercel | `VERCEL_TOKEN`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID` |
| Netlify | `NETLIFY_AUTH_TOKEN`, `NETLIFY_SITE_ID` |

Check that the API permits requests from both page origins before publishing.
To change hosts, edit `deploy/front.toml`, run `python -B -I scripts/gen_front_config.py` and commit both generated files.
The page loads a local stylesheet and keeps the session token in memory.

## Release

1. Open **Actions > Publish web front > Run workflow** on the trusted branch.
2. Choose the reviewed `ref` (default `main`) and `both`. Check the resolved commit before approving production.
3. Check the run result. Vercel receives prebuilt static files. Netlify uses the same artifact with `--no-build`. The final check compares both sites with the artifact and checks framing.
4. Open the DEV preview with `{% netlify https://say-uncheese.netlify.app %}`. Start a workshop and check that the page can reach the API.

The mirror allows at most 12 production deploys per UTC calendar month.
The workflow counts ready production deploys by creation time before publishing. A full budget stops the release.
Use `vercel` or `netlify` to repair one host only when the other already serves the requested commit.
The repair checks the built files against that release and reuses its build ID.

## Roll back

A failed public check fails the run. The workflow attempts to restore each changed host's prior deployment.
Publication across hosts is not atomic. Inspect both origins if a restore fails or no prior release exists.
To roll back manually, run the workflow again with the earlier full commit SHA and `both`.
This uses the current host settings and counts against the mirror limit.
At the cap, wait for the next UTC month before another mirror deploy.
