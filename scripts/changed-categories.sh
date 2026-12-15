#!/usr/bin/env bash
#
# Map changed repository paths to the manifest categories that need syncing.
#
#   changed-categories.sh <changed-path>...
#
# Prints a JSON array of category names. Any config/** change maps to every
# category because policies and registries apply globally. Deleted manifests
# and unrelated paths are ignored: there is nothing left to sync for them.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/lib.sh
source "${SCRIPT_DIR}/lib.sh"

all_categories() {
  local f
  shopt -s nullglob
  for f in "${IMAGES_DIR}"/*.yaml; do
    basename "$f" .yaml
  done
  shopt -u nullglob
}

to_json() {
  sort -u | jq -R -s -c 'split("\n") | map(select(length > 0))'
}

declare -a selected=()
config_changed=false
while (($#)); do
  path=$1
  shift
  case $path in
    config/*)
      config_changed=true
      ;;
    images/*.yaml)
      rest=${path#images/}
      # Only top-level manifests are categories (images/<name>.yaml).
      [[ $rest == */* ]] && continue
      name=${rest%.yaml}
      if [[ -f "${IMAGES_DIR}/${name}.yaml" ]]; then
        selected+=("$name")
      fi
      ;;
  esac
done

if [[ $config_changed == true ]]; then
  all_categories | to_json
  exit 0
fi

if ((${#selected[@]} == 0)); then
  printf '[]\n'
  exit 0
fi

printf '%s\n' "${selected[@]}" | to_json
