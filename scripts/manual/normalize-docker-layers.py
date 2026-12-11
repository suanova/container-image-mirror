#!/usr/bin/env python3
"""Rewrite Docker layer media types in an OCI image manifest.

skopeo/containers-image refuse to convert a manifest whose structure is OCI but
whose layer descriptors use Docker media types:

    creating an updated image manifest: Unknown media type during manifest
    conversion: "application/vnd.docker.image.rootfs.diff.tar.gzip"

`skopeo copy docker://... docker-archive:...` always converts to Docker schema2,
so such an image cannot be exported as a docker-archive at all. The image is
still valid for `docker pull`, which is why it can be published this way and
only fail when a release pipeline tries to save it.

This tool fixes the manifest only: layer blobs are referenced by the same
digest, so no layer data is re-uploaded and a registry push is a pure manifest
PUT. The gzip/OCI mapping is lossless -- `application/vnd.docker.image.rootfs.diff.tar.gzip`
and `application/vnd.oci.image.layer.v1.tar+gzip` describe the same bytes.

Two subcommands:

    normalize --layout DIR --tag REF [--out DIR]
        Edit an `oci:` layout in place (or copy it to --out) so every layer
        descriptor uses an OCI media type. Prints the old and new manifest
        digests. Stops if the manifest is not self-consistent.

    push --layout DIR --tag REF --dest REGISTRY/REPO:TAG [--authfile F]
        Push the layout with skopeo. Because the manifest bytes are rewritten,
        the pushed digest differs from the source: print it so the catalog pin
        can be updated.

Why not `skopeo copy --format oci` to `docker://`?
    The docker:// destination accepts OCI manifests, but it *compresses*
    layers on push (DesiredLayerCompression = Compress). The pinned digest
    changes and, worse, a gzip layer can be recompressed with different bytes.
    Rewriting the manifest keeps every blob's digest intact, so the registry
    stores exactly the bytes the source tag described.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

# Docker layer media types and their OCI equivalents. Only layer descriptors
# are rewritten; config/manifest media types are already OCI in the affected
# images and are left alone.
LAYER_MEDIA_TYPE_MAP = {
    "application/vnd.docker.image.rootfs.diff.tar.gzip":
        "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar":
        "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.docker.image.rootfs.foreign.diff.tar.gzip":
        "application/vnd.oci.image.layer.nondistributable.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.foreign.diff.tar":
        "application/vnd.oci.image.layer.nondistributable.v1.tar",
}

IMAGE_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
IMAGE_INDEX = "application/vnd.oci.image.index.v1+json"


class Refusal(Exception):
    """The input is not a shape this tool can safely normalize."""


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _blob(layout: Path, digest: str) -> bytes:
    return (layout / "blobs/sha256" / digest.split(":", 1)[1]).read_bytes()


def _write_blob(layout: Path, data: bytes) -> str:
    digest = _sha256(data)
    path = layout / "blobs/sha256" / digest.split(":", 1)[1]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


def resolve_manifest_digest(layout: Path, tag: str) -> str:
    index = _read_json(layout / "index.json")
    for entry in index.get("manifests") or []:
        annotations = entry.get("annotations") or {}
        if annotations.get("org.opencontainers.image.ref.name") != tag:
            continue
        if entry.get("mediaType") != IMAGE_MANIFEST:
            raise Refusal(
                f"tag {tag!r} resolves to {entry.get('mediaType')!r}; "
                f"normalizing one image manifest needs {IMAGE_MANIFEST!r}"
            )
        return entry["digest"]
    raise Refusal(f"tag {tag!r} not found in {layout}/index.json")


def normalized_manifest_bytes(raw: bytes) -> tuple[bytes, list[str]]:
    """Return rewritten manifest bytes and the media types that changed."""
    manifest = json.loads(raw)
    changed: list[str] = []
    layers = manifest.get("layers")
    if not isinstance(layers, list) or not layers:
        raise Refusal("manifest has no layers")
    # A text-level replacement keeps every key order, indentation and any
    # formatting quirk of the original manifest, so the only byte difference is
    # the media-type strings themselves.
    text = raw.decode("utf-8")
    counts: dict[str, int] = {}
    for layer in layers:
        media_type = str(layer.get("mediaType", ""))
        counts[media_type] = counts.get(media_type, 0) + 1
    for media_type, expected in counts.items():
        replacement = LAYER_MEDIA_TYPE_MAP.get(media_type)
        if replacement is None:
            continue
        quoted = f'"{media_type}"'
        occurrences = text.count(quoted)
        # Every layer descriptor contributes exactly one occurrence. Anything
        # else means the string also appears somewhere this tool does not
        # understand, and a blanket text replacement would rewrite that too.
        if occurrences != expected:
            raise Refusal(
                f"layer media type {media_type!r}: {occurrences} occurrence(s) "
                f"in the manifest bytes but {expected} layer descriptor(s); "
                "refusing to guess which ones to rewrite"
            )
        text = text.replace(quoted, f'"{replacement}"')
        changed.append(f"{media_type} -> {replacement}")
    if not changed:
        return raw, []
    return text.encode("utf-8"), changed


def normalize_layout(layout: Path, tag: str, out_dir: Path | None) -> tuple[str, str]:
    source_digest = resolve_manifest_digest(layout, tag)
    raw = _blob(layout, source_digest)
    new_raw, changed = normalized_manifest_bytes(raw)
    if not changed:
        return source_digest, source_digest

    target = out_dir or layout
    if out_dir is not None:
        if out_dir.exists():
            raise Refusal(f"--out directory already exists: {out_dir}")
        shutil.copytree(layout, out_dir)
    new_digest = _write_blob(target, new_raw)

    index_path = target / "index.json"
    index = _read_json(index_path)
    for entry in index.get("manifests") or []:
        annotations = entry.get("annotations") or {}
        if annotations.get("org.opencontainers.image.ref.name") != tag:
            continue
        entry["digest"] = new_digest
        entry["size"] = len(new_raw)
    index_path.write_text(
        json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    return source_digest, new_digest


def push_layout(layout: Path, tag: str, dest: str, authfile: Path | None,
                tls_verify: bool) -> None:
    argv = ["skopeo", "copy"]
    if authfile is not None:
        argv += ["--authfile", str(authfile)]
    if not tls_verify:
        argv.append("--dest-tls-verify=false")
    argv += [f"oci:{layout}:{tag}", f"docker://{dest}"]
    subprocess.run(argv, check=True)


def _parse_dest(value: str) -> str:
    if value.startswith("docker://"):
        value = value[len("docker://"):]
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    norm = sub.add_parser("normalize", help="rewrite Docker layer media types in an OCI layout")
    norm.add_argument("--layout", type=Path, required=True)
    norm.add_argument("--tag", required=True,
                      help="tag name used when the layout was created")
    norm.add_argument("--out", type=Path,
                      help="write the fixed layout here instead of in place")

    push = sub.add_parser("push", help="push a normalized layout to a registry")
    push.add_argument("--layout", type=Path, required=True)
    push.add_argument("--tag", required=True)
    push.add_argument("--dest", required=True,
                      help="<registry>/<repository>:<tag>")
    push.add_argument("--authfile", type=Path)
    push.add_argument("--dest-tls-verify", choices=["true", "false"],
                      default="true")

    args = ap.parse_args(argv)

    if args.command == "normalize":
        try:
            old, new = normalize_layout(args.layout, args.tag, args.out)
        except Refusal as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if old == new:
            print(f"already normalized: {old}")
        else:
            print(f"old digest: {old}")
            print(f"new digest: {new}")
        return 0

    if args.command == "push":
        try:
            old = resolve_manifest_digest(args.layout, args.tag)
            push_layout(args.layout, args.tag, _parse_dest(args.dest),
                        args.authfile, args.dest_tls_verify == "true")
        except (Refusal, subprocess.CalledProcessError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"pushed: {_parse_dest(args.dest)}")
        print(f"manifest digest: {old}")
        return 0

    raise AssertionError(f"unhandled command {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
