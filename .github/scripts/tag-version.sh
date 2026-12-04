#!/bin/sh
# Tags HEAD as v<version>, the version in python/pyproject.toml, and pushes
# the tag to origin. Run it at the repository root. It does nothing when
# origin already has the tag, and it never moves or replaces a tag.
set -eu
version=$(python3 -c '
import tomllib
with open("python/pyproject.toml", "rb") as f:
    print(tomllib.load(f)["project"]["version"])
')
tag=v$version

# Returns 0 when origin has $tag and 1 when it has not. Stops the script when
# origin cannot be read; ls-remote --exit-code exits 2 for a missing tag.
has_tag_on_origin() {
  status=0
  git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null ||
    status=$?
  case $status in
  0) return 0 ;;
  2) return 1 ;;
  *)
    echo "cannot read tags from origin" >&2
    exit 1
    ;;
  esac
}

if has_tag_on_origin; then
  echo "$tag already exists; nothing to tag"
  exit 0
fi

git tag -a "$tag" -m "$tag"
# A push without --force refuses to replace a tag. When another run pushed
# the same tag first, that refusal is not a failure.
if ! git push origin "refs/tags/$tag"; then
  has_tag_on_origin || exit 1
  echo "$tag was pushed by another run; nothing to tag"
  exit 0
fi
echo "pushed $tag at $(git rev-parse --short HEAD)"
