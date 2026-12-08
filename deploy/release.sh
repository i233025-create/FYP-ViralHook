#!/usr/bin/env bash
# Put the last version of main that passed the CD workflow on this PC, then start it.
# Evaluation day and testing only; deploy/stop.sh turns everything off again.
set -euo pipefail
cd "$(dirname "$0")/.."
API="https://api.github.com/repos/i233025-create/FYP-ViralHook/actions/workflows/cd.yml/runs"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "There are uncommitted changes here. Commit them first."; exit 1
fi
SHA=$(curl -fsS -m 20 "$API?branch=main&status=success&per_page=1" |
  python3 -c 'import json,sys; r=json.load(sys.stdin)["workflow_runs"]; print(r[0]["head_sha"] if r else "")')
[ -n "$SHA" ] || { echo "No version of main has passed CD yet."; exit 1; }

git fetch -q origin main
git merge-base --is-ancestor "$SHA" origin/main || { echo "Version $SHA is not on main."; exit 1; }
git checkout -q --detach "$SHA"
echo "Version: $(git log -1 --format='%h %s')   (back to your branch later: git switch -)"
(cd frontend_extracted/frontend && npm ci --silent)
exec deploy/start.sh
