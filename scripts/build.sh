#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
: "${IMAGE_REPOSITORY:?set the approved repository}" "${IMAGE_TAG:?set the commit tag}" "${TARGET_PLATFORM:?set the target Linux platform}"
test "$IMAGE_TAG" = "$(git rev-parse HEAD)" || { echo "Use the full commit as IMAGE_TAG" >&2; exit 2; }
test -z "$(git status --porcelain)" || { echo "Commit pending changes before building" >&2; exit 2; }
exec docker buildx build --platform "$TARGET_PLATFORM" --load --tag "$IMAGE_REPOSITORY:$IMAGE_TAG" .
