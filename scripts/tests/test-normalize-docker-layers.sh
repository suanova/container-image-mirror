#!/usr/bin/env bash
# Regression for scripts/manual/normalize-docker-layers.py.
#
# An OCI manifest that carries Docker layer media types cannot be exported as a
# docker-archive: containers/image refuses the schema conversion with
#   Unknown media type during manifest conversion:
#   "application/vnd.docker.image.rootfs.diff.tar.gzip"
# The normalizer rewrites only those descriptor strings, leaving every blob
# digest untouched. This test pins that contract without network access.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TOOL="${ROOT}/scripts/manual/normalize-docker-layers.py"
FIXTURE="${ROOT}/scripts/tests/fixtures/oci-layout"

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

python3 -I "${TOOL}" normalize --layout "${FIXTURE}" --tag test \
  --out "${TMP}/fixed" >"${TMP}/normalize.out" 2>&1 \
  || fail "normalize failed: $(cat "${TMP}/normalize.out")"

grep -q '^old digest: sha256:2af19a29a7ede187ca9e3a4c642eeda4f1fe24652f5363b04b03818cd3e1af16$' \
  "${TMP}/normalize.out" || fail "unexpected old digest: $(cat "${TMP}/normalize.out")"

python3 -I - "${TMP}/fixed" <<'PY'
import json
import sys
from pathlib import Path

layout = Path(sys.argv[1])
index = json.loads((layout / "index.json").read_text())
entry = index["manifests"][0]
manifest = json.loads(
    (layout / "blobs/sha256" / entry["digest"].split(":", 1)[1]).read_bytes()
)

types = [layer["mediaType"] for layer in manifest["layers"]]
assert types == [
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+gzip",
], types

# Layer and config descriptors keep their digests: the rewrite must not touch
# blob content, or a registry push would re-upload layers and change the image.
assert manifest["layers"][0]["digest"] == "sha256:" + "a" * 64
assert manifest["layers"][1]["digest"] == "sha256:" + "c" * 64
assert manifest["config"]["digest"] == "sha256:" + "b" * 64
assert entry["annotations"]["org.opencontainers.image.ref.name"] == "test"
assert entry["size"] == (layout / "blobs/sha256" / entry["digest"].split(":", 1)[1]).stat().st_size
PY

# Normalizing an already-normalized layout is a no-op, not a second rewrite.
python3 -I "${TOOL}" normalize --layout "${TMP}/fixed" --tag test \
  >"${TMP}/again.out" 2>&1 || fail "second normalize failed"
grep -q '^already normalized: ' "${TMP}/again.out" \
  || fail "second run must report already normalized: $(cat "${TMP}/again.out")"

# A Docker media type that also appears outside a layer descriptor would make a
# blanket string replacement unsafe; the tool must refuse instead.
cp -a "${FIXTURE}" "${TMP}/ambiguous"
python3 -I - "${TMP}/ambiguous" <<'PY'
import json
import sys
from pathlib import Path

layout = Path(sys.argv[1])
index = json.loads((layout / "index.json").read_text())
entry = index["manifests"][0]
path = layout / "blobs/sha256" / entry["digest"].split(":", 1)[1]
manifest = json.loads(path.read_bytes())
manifest["annotations"] = {
    "test.example/note": "application/vnd.docker.image.rootfs.diff.tar.gzip",
}
path.write_bytes(json.dumps(manifest, indent=4).encode())
import hashlib
digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
(layout / "blobs/sha256" / digest.split(":", 1)[1]).write_bytes(path.read_bytes())
entry["digest"] = digest
entry["size"] = path.stat().st_size
(layout / "index.json").write_text(json.dumps(index, indent=2) + "\n")
PY
if python3 -I "${TOOL}" normalize --layout "${TMP}/ambiguous" --tag test \
  >"${TMP}/ambiguous.out" 2>&1; then
  fail "normalize must refuse a media type that appears outside layer descriptors"
fi
grep -q 'refusing to guess' "${TMP}/ambiguous.out" \
  || fail "unexpected refusal message: $(cat "${TMP}/ambiguous.out")"

echo "ok - normalize-docker-layers"
