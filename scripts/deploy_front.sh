#!/usr/bin/env bash
# Publish the web front from this machine: Vercel (main site) and the Netlify mirror (DEV embed).
# It uses the vercel and netlify CLIs that are already signed in here. It creates no tokens and
# stores none. One build goes to both hosts; both must then serve the same SHA and build id.
# usage: scripts/deploy_front.sh [both|vercel|netlify]
set -euo pipefail
cd "$(dirname "$0")/.."
target="${1:-both}"
case "$target" in both|vercel|netlify) ;; *) echo "usage: $0 [both|vercel|netlify]" >&2; exit 2 ;; esac

fail() { echo "deploy_front: $*" >&2; exit 1; }

# Release the commit at HEAD, which must already be on origin/main. Everything below runs in a
# clean export of that commit, so untracked or ignored files here can never reach the build.
git fetch -q origin main
sha=$(git rev-parse HEAD)
git merge-base --is-ancestor "$sha" origin/main || fail "HEAD $sha is not on origin/main"
work=$(mktemp -d)
trap 'python3 -I -c "import shutil, sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" "$work"' EXIT
mkdir "$work/src"
git archive "$sha" | tar -x -C "$work/src"
cd "$work/src"

# The local CLIs must match the pins in versions.lock.
pin() { sed -n "s/^$1=//p" versions.lock; }
have_vercel=$(vercel --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)
have_netlify=$(netlify --version 2>/dev/null | grep -oE 'netlify-cli/[0-9]+\.[0-9]+\.[0-9]+' | cut -d/ -f2 || true)
[ "$have_vercel" = "$(pin vercel)" ] || fail "vercel CLI ${have_vercel:-missing}, want $(pin vercel)"
[ "$have_netlify" = "$(pin netlify-cli)" ] || fail "netlify CLI ${have_netlify:-missing}, want $(pin netlify-cli)"

setting() { python3 -I -c 'import sys, tomllib; print(tomllib.load(open("deploy/front.toml", "rb"))[sys.argv[1]])' "$1"; }
api=$(setting api_origin); team=$(setting vercel_team); project=$(setting vercel_project)
main_url=$(setting vercel_url); mirror_url=$(setting netlify_url); site_name=$(setting netlify_site); cap=$(setting monthly_cap)
python3 -B -I scripts/gen_front_config.py --check

# Build once, stamped with the release SHA.
(cd web && npm ci --no-audit --no-fund >/dev/null && \
  VITE_SAY_UNCHEESE_API_ORIGIN="$api" SAY_UNCHEESE_BUILD_SHA="$sha" npm run build >/dev/null)
python3 -I -c 'import json, re, sys; d = json.load(open("web/dist/front.json")); sys.exit(not (d["sha"] == sys.argv[1] and re.fullmatch(r"[A-Za-z0-9._-]+", d["build"])))' "$sha" \
  || fail "web/dist/front.json does not name $sha"

python3 -B -I scripts/check_front.py --write-manifest

# A single-host repair reuses the healthy host's release id after matching the files.
if [ "$target" != both ]; then
  healthy=$([ "$target" = vercel ] && echo "$mirror_url" || echo "$main_url")
  python3 -B -I scripts/check_front.py "$healthy" --sha "$sha" --repair web/dist
fi
build=$(python3 -I -c 'import json; print(json.load(open("web/dist/front.json"))["build"])')

site_id=""; old_netlify=""; old_vercel=""
if [ "$target" != vercel ]; then
  netlify api getSite --data "{\"site_id\": \"$site_name.netlify.app\"}" > "$work/site.json"
  site_id=$(python3 -I -c 'import json, sys; d = json.load(open(sys.argv[1])); assert d["name"] == sys.argv[2]; print(d["id"])' "$work/site.json" "$site_name")
  old_netlify=$(python3 -I -c 'import json, sys; print((json.load(open(sys.argv[1])).get("published_deploy") or {}).get("id", ""))' "$work/site.json")
  netlify api listSiteDeploys --data "{\"site_id\": \"$site_id\", \"per_page\": 100}" > "$work/deploys.json"
  python3 -B -I scripts/netlify_deploy_budget.py --month "$(date -u +%Y-%m)" --cap "$cap" < "$work/deploys.json" \
    || fail "the Netlify mirror has used its $cap production deploys this month"
fi

if [ "$target" != netlify ]; then
  stage="$work/vercel"; mkdir -p "$stage/.vercel/output"
  (cd "$stage" && vercel link --yes --project "$project" --scope "$team" >/dev/null 2>&1) || fail "vercel link failed"
  # Deploy only from a folder whose link names this project (never another project in the team).
  linked=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["projectId"])' "$stage/.vercel/project.json")
  want=$(vercel project inspect "$project" --scope "$team" 2>&1 | awk '$1 == "ID" {print $2; exit}')
  [ -n "$want" ] && [ "$linked" = "$want" ] || fail "staging is linked to ${linked:-nothing}, not $project (${want:-unknown})"
  echo "deploy_front: vercel staging linked to $project ($linked)"
  old_vercel=$(cd "$stage" && vercel ls "$project" --scope "$team" --prod 2>/dev/null | grep -oE 'https://[a-z0-9.-]+\.vercel\.app' | head -1 || true)
  python3 -B -I scripts/gen_front_config.py --prebuilt "$stage/.vercel/output/config.json"
  cp -R web/dist "$stage/.vercel/output/static"
  (cd "$stage" && vercel deploy --prebuilt --prod --yes --scope "$team" >/dev/null) || fail "vercel deploy failed"
fi
if [ "$target" != vercel ]; then
  netlify deploy --prod --no-build --dir web/dist --site "$site_id" > "$work/netlify.log" 2>&1 || { cat "$work/netlify.log" >&2; fail "netlify deploy failed"; }
fi

if python3 -B -I scripts/check_front.py "$main_url" "$mirror_url" --sha "$sha" --build "$build"; then
  echo "deploy_front: $sha ($build) is live on $main_url and $mirror_url"
  exit 0
fi
echo "deploy_front: the public check failed; restoring the previous releases" >&2
if [ -n "$old_netlify" ]; then
  netlify api restoreSiteDeploy --data "{\"site_id\": \"$site_id\", \"deploy_id\": \"$old_netlify\"}" >/dev/null || echo "deploy_front: Netlify restore failed" >&2
fi
if [ -n "$old_vercel" ]; then
  (cd "$stage" && vercel rollback "$old_vercel" --yes --scope "$team" >/dev/null) || echo "deploy_front: Vercel rollback failed" >&2
fi
exit 1
