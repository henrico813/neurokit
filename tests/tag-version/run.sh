#!/bin/sh
# Runs .github/scripts/tag-version.sh in a scratch clone whose origin is a
# bare repository in a temporary folder, so no test touches GitHub.
set -eu
script=$(cd "$(dirname "$0")/../.." && pwd)/.github/scripts/tag-version.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Prints a failure and stops the test.
fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Makes a fresh origin and a clone of it whose one commit has version $1.
start_clone() {
  cd "$work"
  rm -rf origin.git clone
  git init -q --bare origin.git
  git clone -q origin.git clone 2>/dev/null
  cd clone
  git config user.name test
  git config user.email test@example.com
  commit_version "$1"
}

# Commits pyproject.toml with version $1 and pushes it to origin.
commit_version() {
  printf '[project]\nname = "neurokit-broker"\nversion = "%s"\n' "$1" \
    >pyproject.toml
  git add pyproject.toml
  git commit -q --allow-empty -m "version $1"
  git push -q origin HEAD:main
}

# Prints the commit that tag $1 names in origin.
show_origin_tag_commit() {
  git -C "$work/origin.git" rev-parse "refs/tags/$1^{commit}"
}

# A new version gets an annotated tag on the pushed commit, like the tags
# made by hand. Without it, installs from the tag wait for someone to tag.
start_clone 1.5.0
sh "$script" >/dev/null || fail "new version: the script failed"
[ "$(show_origin_tag_commit v1.5.0)" = "$(git rev-parse HEAD)" ] ||
  fail "new version: origin's v1.5.0 is not on HEAD"
[ "$(git -C "$work/origin.git" cat-file -t refs/tags/v1.5.0)" = tag ] ||
  fail "new version: v1.5.0 is not an annotated tag"

# A later commit with the same version leaves the tag where it was, since a
# moved tag changes the code an install of that version gets. CI checks out
# without tags, so the clone drops its own copy first.
start_clone 1.5.0
git tag -a v1.5.0 -m v1.5.0
git push -q origin refs/tags/v1.5.0
tagged=$(git rev-parse HEAD)
git tag -d v1.5.0 >/dev/null
commit_version 1.5.0
sh "$script" >/dev/null || fail "tagged version: the script failed"
[ "$(show_origin_tag_commit v1.5.0)" = "$tagged" ] ||
  fail "tagged version: origin's v1.5.0 moved"

# The script reads the version from this file of the real repository too.
[ -f "$(dirname "$script")/../../pyproject.toml" ] ||
  fail "real repository: no pyproject.toml at its root"

echo "tag-version: 3 checks passed"
