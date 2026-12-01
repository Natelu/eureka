#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${IMAGE_REPOSITORY:?set the approved repository}" "${IMAGE_TAG:?set the image tag}" "${TARGET_PLATFORM:?set the target Linux platform}"
head_commit=$(git rev-parse HEAD)
GIT_COMMIT=${GIT_COMMIT:-$head_commit}
test "$GIT_COMMIT" = "$head_commit" || { echo "GIT_COMMIT must equal HEAD when building" >&2; exit 2; }
test -z "$(git status --porcelain)" || { echo "Commit pending changes before building" >&2; exit 2; }
[[ "$IMAGE_TAG" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$ ]] ||
  { echo "Invalid IMAGE_TAG" >&2; exit 2; }

image="$IMAGE_REPOSITORY:$IMAGE_TAG"
revision="org.opencontainers.image.revision=$GIT_COMMIT"
if [ -n "${BUILD_SSH_HOST:-}" ]; then
  [[ "$IMAGE_REPOSITORY" =~ ^[a-z0-9._:/-]+$ && "$TARGET_PLATFORM" =~ ^linux/(amd64|arm64)$ ]] ||
    { echo "Invalid remote image repository or platform" >&2; exit 2; }
  git archive --format=tar "$GIT_COMMIT" |
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5 -- "$BUILD_SSH_HOST" \
      "docker build --platform $TARGET_PLATFORM --label $revision --tag $image -"
else
  git archive --format=tar "$GIT_COMMIT" |
    docker buildx build --platform "$TARGET_PLATFORM" --load --label "$revision" --tag "$image" -
fi
