#!/usr/bin/env python3
"""Retain and verify exactly the three newest Artifact Registry images."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Sequence

KEEP_IMAGES = 3
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
Runner = Callable[..., subprocess.CompletedProcess[str]]
ChildrenOf = Callable[[str, str], tuple[str, ...]]
_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class RegistryPruneError(RuntimeError):
    """A safe operator-facing registry cleanup failure."""


def _run(command: Sequence[str], runner: Runner) -> str:
    result = runner(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise RegistryPruneError("Artifact Registry command failed; inspect the CI step")
    return result.stdout


def _versions(image: str, runner: Runner) -> tuple[str, ...]:
    output = _run(
        (
            "gcloud",
            "artifacts",
            "docker",
            "images",
            "list",
            image,
            "--sort-by=~UPDATE_TIME",
            "--format=value(version)",
        ),
        runner,
    )
    versions = tuple(line.strip() for line in output.splitlines() if line.strip())
    invalid = tuple(version for version in versions if _DIGEST.fullmatch(version) is None)
    if invalid:
        raise RegistryPruneError("Artifact Registry returned a malformed image digest")
    if len(set(versions)) != len(versions):
        raise RegistryPruneError("Artifact Registry returned duplicate image digests")
    return versions


def _registry_children(image: str, version: str) -> tuple[str, ...]:
    """Digests an image index points at; empty for a plain manifest."""

    host, _, path = image.partition("/")
    token = _run(("gcloud", "auth", "print-access-token"), subprocess.run).strip()
    request = urllib.request.Request(
        f"https://{host}/v2/{path}/manifests/{version}",
        headers={"Authorization": f"Bearer {token}", "Accept": _MANIFEST_TYPES},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            manifest = json.load(response)
    except (OSError, ValueError) as exc:
        raise RegistryPruneError("Artifact Registry manifest read failed") from exc
    return tuple(child["digest"] for child in manifest.get("manifests", ()))


def prune_registry(
    image: str,
    current_image: str,
    *,
    runner: Runner = subprocess.run,
    children_of: ChildrenOf = _registry_children,
) -> tuple[str, ...]:
    """Delete older versions and prove the expected versions remain."""

    current_digest = current_image.rpartition("@")[2]
    if _DIGEST.fullmatch(current_digest) is None:
        raise RegistryPruneError("current image must be an immutable sha256 digest reference")

    before = _versions(image, runner)
    if current_digest not in before:
        raise RegistryPruneError("the deployed image digest is MISSING from Artifact Registry")
    # A pushed image is an index plus child manifests (platform image, build attestation), and
    # the registry refuses to delete a child while its index exists. Only top-level entries
    # count as images; each kept one keeps its children.
    children = {version: children_of(image, version) for version in before}
    nested = {child for kids in children.values() for child in kids}
    others = [v for v in before if v not in nested and v != current_digest]
    keep = {current_digest, *others[: KEEP_IMAGES - 1]}
    keep |= {child for version in tuple(keep) for child in children[version]}

    # Parents first. A failed delete is not raised here: the listing below is the proof.
    for version in sorted((v for v in before if v not in keep), key=lambda v: v in nested):
        runner(
            (
                "gcloud",
                "artifacts",
                "docker",
                "images",
                "delete",
                f"{image}@{version}",
                "--delete-tags",
                "--quiet",
            ),
            check=False,
            capture_output=True,
            text=True,
        )

    remaining = _versions(image, runner)
    if current_digest not in remaining:
        raise RegistryPruneError("registry prune removed the deployed image")
    if set(remaining) != keep & set(before):
        raise RegistryPruneError(
            "registry prune verification failed: expected the three newest available images"
        )
    return remaining


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--current-image", required=True)
    args = parser.parse_args(argv)
    try:
        remaining = prune_registry(args.image, args.current_image)
    except RegistryPruneError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"registry prune verified: {len(remaining)} image(s), newest {KEEP_IMAGES} retained")
    return 0


if __name__ == "__main__":
    sys.exit(main())
