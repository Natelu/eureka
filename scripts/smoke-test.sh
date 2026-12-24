#!/bin/sh
set -eu
: "${KUBE_CONTEXT:?set test context}" "${NAMESPACE:?set test namespace}"
for probe in live ready; do
  response=$(kubectl --context "$KUBE_CONTEXT" --request-timeout=10s get --raw "/api/v1/namespaces/$NAMESPACE/services/http:${RELEASE_NAME:-eureka-v2}-api:http/proxy/health/$probe")
  printf '%s' "$response" | python3 -c 'import json, sys; sys.exit(json.load(sys.stdin) != {"status": sys.argv[1]})' "$probe"
done
