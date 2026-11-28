#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
: "${KUBE_CONTEXT:?set test context}" "${NAMESPACE:?set test namespace}" "${IMAGE_REPOSITORY:?set approved repository}" "${IMAGE_DIGEST:?set published digest}" "${MIGRATION_SECRET_NAME:?set existing dedicated database Secret name}"

operation=migrate
case "$#:${1:-}" in
  0:) ;;
  1:--register-installation)
    : "${INSTALLATION_SECRET_NAME:?set the same installation Secret used by the runtime}"
    operation=register
    ;;
  1:--grant-runtime)
    : "${RUNTIME_DATABASE_ROLE:?set the existing dedicated database runtime login role}"
    operation=grant
    ;;
  *) echo "Usage: $0 [--register-installation | --grant-runtime]" >&2; exit 2 ;;
esac

set -- eureka-v2 deploy/helm/eureka --namespace "$NAMESPACE" --show-only templates/migration.yaml \
  --set migration.enabled=true --set-string "migration.secretName=$MIGRATION_SECRET_NAME" \
  --set-string "image.repository=$IMAGE_REPOSITORY" --set-string "image.digest=$IMAGE_DIGEST"
if [ -n "${PRELOADED_IMAGE_NODE:-}" ]; then
  set -- "$@" --set-string "image.preloadedNode=$PRELOADED_IMAGE_NODE"
fi
if [ -n "${IMAGE_PULL_SECRET_NAME:-}" ]; then
  set -- "$@" --set-string "image.pullSecretName=$IMAGE_PULL_SECRET_NAME"
fi
if [ "$operation" = register ]; then
  set -- "$@" --set migration.registerInstallation=true --set-string "installationSecretName=$INSTALLATION_SECRET_NAME"
fi
if [ "$operation" = grant ]; then
  set -- "$@" --set-string "migration.runtimeRole=$RUNTIME_DATABASE_ROLE"
fi
manifest=$(helm template "$@")
printf 'Context=%s namespace=%s %s image=%s@%s\n' "$KUBE_CONTEXT" "$NAMESPACE" "$operation" "$IMAGE_REPOSITORY" "$IMAGE_DIGEST"
printf '%s\n' "$manifest"
if [ "${APPLY:-0}" = 1 ]; then
  job=$(printf '%s\n' "$manifest" | kubectl --context "$KUBE_CONTEXT" -n "$NAMESPACE" create -f - -o name)
  kubectl --context "$KUBE_CONTEXT" -n "$NAMESPACE" wait --for=condition=Complete --timeout=195s "$job"
fi
