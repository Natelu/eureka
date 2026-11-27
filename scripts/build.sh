#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${IMAGE_REPOSITORY:?set the approved repository}" "${IMAGE_TAG:?set the commit tag}" "${TARGET_PLATFORM:?set the target Linux platform}"
test "$IMAGE_TAG" = "$(git rev-parse HEAD)" || { echo "Use the full commit as IMAGE_TAG" >&2; exit 2; }
test -z "$(git status --porcelain)" || { echo "Commit pending changes before building" >&2; exit 2; }
if [ -n "${BUILD_SSH_HOST:-}" ]; then
  [[ "$IMAGE_REPOSITORY" =~ ^[a-z0-9._:/-]+$ && "$TARGET_PLATFORM" =~ ^linux/(amd64|arm64)$ ]] ||
    { echo "Invalid remote image repository or platform" >&2; exit 2; }
  git archive --format=tar "$IMAGE_TAG" |
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5 -- "$BUILD_SSH_HOST" \
      "docker build --platform $TARGET_PLATFORM --tag $IMAGE_REPOSITORY:$IMAGE_TAG -"
  exit
fi
exec docker buildx build --platform "$TARGET_PLATFORM" --load --tag "$IMAGE_REPOSITORY:$IMAGE_TAG" .
