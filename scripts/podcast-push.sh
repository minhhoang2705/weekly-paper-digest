#!/usr/bin/env bash
# CI only, used by the podcast job: commit the given files and push them to main.
#
# main can move while a run is going (a merge, another workflow) and docs/ is generated, so a lost
# race is not merged: the files are put on the newest main again and the site is rebuilt there.
#
#   scripts/podcast-push.sh "<commit message>" <file>...
# Files that do not exist are left out. PODCAST_REBUILD=1 also rebuilds docs/ and commits it.
# The attempt record is merged week by week, so a change made to other weeks on main is kept.
set -euo pipefail

if [[ "${GITHUB_ACTIONS:-}" != true ]]; then
  echo "CI only: this script discards local changes." >&2
  exit 1
fi

message="$1"
shift
attempts=state/podcast_attempts.json
keep="$(mktemp -d)"
trap 'rm -rf -- "$keep"' EXIT
files=()
for file in "$@"; do
  if [[ -f "$file" ]]; then
    mkdir -p -- "$keep/ours/$(dirname -- "$file")"
    cp -- "$file" "$keep/ours/$file"
    files+=("$file")
  fi
done
if [[ ${#files[@]} -eq 0 ]]; then
  echo "Nothing to commit."
  exit 0
fi

# What the attempt record held when this run changed it: the common ancestor of the merge.
git show "HEAD:$attempts" >"$keep/base.json" 2>/dev/null || echo '{}' >"$keep/base.json"

# A week this run changed takes this run's entry; every other week stays as main has it.
merge_attempts() {
  python3 - "$keep/base.json" "$keep/ours/$attempts" "$attempts" <<'PY'
import json, sys
from pathlib import Path

base, ours, target = (Path(path) for path in sys.argv[1:4])
base, ours = json.loads(base.read_text()), json.loads(ours.read_text())
merged = json.loads(target.read_text()) if target.exists() else {}
for week, entry in ours.items():
    if entry != base.get(week):
        merged[week] = entry
target.write_text(json.dumps(merged, indent=1, sort_keys=True) + "\n")
PY
}

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

for attempt in 1 2 3; do
  git fetch --quiet origin main
  git reset --quiet --hard origin/main
  for file in "${files[@]}"; do
    mkdir -p -- "$(dirname -- "$file")"
    if [[ "$file" == "$attempts" ]]; then
      merge_attempts
    else
      cp -- "$keep/ours/$file" "$file"
    fi
  done
  paths=("${files[@]}")
  if [[ -n "${PODCAST_REBUILD:-}" ]]; then
    uv run --frozen weekly-site
    paths+=(docs)
  fi
  git add -- "${paths[@]}"
  # weekly-site rewrites the feed's lastBuildDate on every run, so that alone is not a change.
  if git diff --cached --quiet -- . ':(exclude)docs/feed.xml'; then
    echo "Nothing changed, nothing to commit."
    exit 0
  fi
  git commit --quiet -m "$message"
  if git push --quiet origin HEAD:main; then
    if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
      echo "pushed=true" >> "$GITHUB_OUTPUT"
    fi
    exit 0
  fi
  echo "The push was refused (attempt $attempt of 3); starting again from the newest main."
done
echo "::error::Could not push to main after 3 attempts." >&2
exit 1
