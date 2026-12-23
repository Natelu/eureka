#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
: "${KUBE_CONTEXT:?set test context}" "${NAMESPACE:?set test namespace}" "${IMAGE_REPOSITORY:?set approved repository}" "${IMAGE_DIGEST:?set published digest}"
digest_hex=${IMAGE_DIGEST#sha256:}
case "$digest_hex" in
  *[!0-9a-f]*) echo 'Invalid IMAGE_DIGEST' >&2; exit 2 ;;
esac
if [ "$digest_hex" = "$IMAGE_DIGEST" ] || [ "${#digest_hex}" -ne 64 ]; then
  echo 'Invalid IMAGE_DIGEST' >&2
  exit 2
fi
release=${RELEASE_NAME:-eureka-v2}
set -- "$release" deploy/helm/eureka --namespace "$NAMESPACE" --values deploy/helm/registry-pull.yaml --set-string "image.repository=$IMAGE_REPOSITORY" --set-string "image.digest=$IMAGE_DIGEST" --set migration.beforeRollout=true
if [ -n "${MIGRATION_SECRET_NAME:-}" ]; then
  set -- "$@" --set-string "migration.secretName=$MIGRATION_SECRET_NAME"
fi
if [ -n "${RUNTIME_DATABASE_ROLE:-}" ]; then
  set -- "$@" --set-string "migration.runtimeRole=$RUNTIME_DATABASE_ROLE"
fi
if [ -n "${PRELOADED_IMAGE_NODE:-}" ]; then
  set -- "$@" --set-string "image.preloadedNode=$PRELOADED_IMAGE_NODE"
fi
if [ -n "${IMAGE_PULL_SECRET_NAME:-}" ]; then
  set -- "$@" --set-string "image.pullSecretName=$IMAGE_PULL_SECRET_NAME"
fi
if [ "$KUBE_CONTEXT" = kubernetes-admin@kubernetes ] && [ "$NAMESPACE" = eureka-dev ] && [ "$release" = eureka-v2 ]; then
  set -- "$@" --values deploy/eureka-dev.tools.yaml
fi
if [ -n "${DEPLOY_VALUES:-}" ]; then
  set -- "$@" --values "$DEPLOY_VALUES"
fi
echo "Context=$KUBE_CONTEXT namespace=$NAMESPACE image=$IMAGE_REPOSITORY@$IMAGE_DIGEST"
case "${APPLY:-0}" in
  template) helm template "$@"; exit ;;
  0|1) ;;
  *) echo 'APPLY must be 0 or 1' >&2; exit 2 ;;
esac

set -- "$@" --kube-context "$KUBE_CONTEXT" --reset-then-reuse-values --atomic --wait --timeout 3m
# Summarize the server-side preview without printing release values or Secret manifests.
set -o pipefail
helm upgrade --install "$@" --dry-run=server --hide-secret -o json |
  python3 -c '
import json, re, sys
preview = json.load(sys.stdin)
for hook in preview.get("hooks") or []:
    if hook.get("kind") == "Job" and hook["name"].endswith("-db-upgrade"):
        print(hook["name"], "upgrade database and grant runtime privileges before rollout")
for doc in preview["manifest"].split("\n---"):
    if re.search(r"^kind: Deployment$", doc, re.M):
        name = re.search(r"^  name: (.+)$", doc, re.M)[1]
        images = re.findall(r"^ +image: (.+)$", doc, re.M)
        policy = re.findall(r"^ +imagePullPolicy: (.+)$", doc, re.M)
        print(name, *images, *policy)
'
if [ "${APPLY:-0}" = 1 ]; then
  helm upgrade --install "$@"
else
  echo 'Preview only. Use make deploy APPLY=1 to deploy.'
fi
