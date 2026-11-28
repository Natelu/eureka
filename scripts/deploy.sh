#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
: "${KUBE_CONTEXT:?set test context}" "${NAMESPACE:?set test namespace}" "${IMAGE_REPOSITORY:?set approved repository}" "${IMAGE_DIGEST:?set published digest}"
set -- eureka-v2 deploy/helm/eureka --namespace "$NAMESPACE" --set-string "image.repository=$IMAGE_REPOSITORY" --set-string "image.digest=$IMAGE_DIGEST"
if [ -n "${PRELOADED_IMAGE_NODE:-}" ]; then
  set -- "$@" --set-string "image.preloadedNode=$PRELOADED_IMAGE_NODE"
fi
if [ -n "${IMAGE_PULL_SECRET_NAME:-}" ]; then
  set -- "$@" --set-string "image.pullSecretName=$IMAGE_PULL_SECRET_NAME"
fi
if [ -n "${DEPLOY_VALUES:-}" ]; then
  set -- "$@" --values "$DEPLOY_VALUES"
fi
echo "Context=$KUBE_CONTEXT namespace=$NAMESPACE image=$IMAGE_REPOSITORY@$IMAGE_DIGEST"
helm template "$@"
if [ "${APPLY:-0}" = 1 ]; then
  helm upgrade --install "$@" --kube-context "$KUBE_CONTEXT" --atomic --wait --timeout 3m
  kubectl --context "$KUBE_CONTEXT" -n "$NAMESPACE" rollout status deployment/eureka-v2-api --timeout=90s
fi
