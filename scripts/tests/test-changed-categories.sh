#!/usr/bin/env bash
# Regression: changed-categories.sh maps push paths to manifest categories.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRIPT="${ROOT}/scripts/changed-categories.sh"

fail() { echo "FAIL: $*" >&2; exit 1; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "${tmp}/images/sub"
for c in kubernetes networking storage; do
  : >"${tmp}/images/${c}.yaml"
done
: >"${tmp}/images/sub/nested.yaml"
: >"${tmp}/images/notes.yml"

run() {
  IMAGES_DIR="${tmp}/images" "$SCRIPT" "$@"
}

expect() {
  local want=$1 got
  shift
  got=$(run "$@")
  [[ $got == "$want" ]] || fail "args=[$*] want=${want} got=${got}"
}

expect '["networking"]' images/networking.yaml
expect '["kubernetes","networking"]' images/networking.yaml images/kubernetes.yaml images/networking.yaml
expect '["kubernetes","networking","storage"]' config/policies.yaml
expect '["kubernetes","networking","storage"]' images/networking.yaml config/registries.yaml
expect '[]' images/deleted.yaml
expect '[]' images/sub/nested.yaml images/notes.yml README.md index.json
expect '[]'
expect '["storage"]' images/network.yaml images/storage.yaml

printf 'ok - changed-categories mapping\n'
