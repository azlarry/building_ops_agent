#!/bin/sh
# Fails if any commit in the given rev-list range has an author or committer
# email other than the GitHub noreply address. Used by CI on every push / PR.
#
#   scripts/check-commit-identity.sh <rev-list args...>
#   e.g. scripts/check-commit-identity.sh origin/main..HEAD
set -eu
expected="62353121+azlarry@users.noreply.github.com"
if [ "$#" -eq 0 ]; then
  echo "usage: $0 <rev-list range>" >&2
  exit 2
fi
bad=0
checked=0
for sha in $(git rev-list "$@"); do
  checked=$((checked + 1))
  author="$(git log -1 --format=%ae "$sha")"
  committer="$(git log -1 --format=%ce "$sha")"
  if [ "$author" != "$expected" ] || [ "$committer" != "$expected" ]; then
    short="$(git log -1 --format=%h "$sha")"
    echo "BAD $short author=$author committer=$committer" >&2
    bad=$((bad + 1))
  fi
done
echo "checked $checked commit(s), $bad with a wrong identity"
[ "$bad" -eq 0 ]
