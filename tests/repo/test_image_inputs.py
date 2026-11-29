"""The image's downloads are pinned: the base image by its multi-arch index digest, and each
Isabelle tarball by the SHA-256 Isabelle publishes (deploy/isabelle_checksums.txt), which the
Dockerfile checks before it unpacks the tarball. The Python packages are pinned by the lock
(tests/repo/test_lock.py)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")


def _checksums() -> dict:
    out = {}
    text = (ROOT / "deploy" / "isabelle_checksums.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            match = re.fullmatch(r"([0-9a-f]{64})  (\S+\.tar\.gz)", line)
            assert match, f"not '<sha256>  <tarball>': {line!r}"
            assert match.group(2) not in out, f"{match.group(2)} twice"
            out[match.group(2)] = match.group(1)
    return out


def test_the_base_image_is_pinned_by_digest_with_its_date() -> None:
    froms = re.findall(r"^FROM (\S+)", DOCKERFILE, re.M)
    assert len(froms) == 1 and re.fullmatch(r"python:3\.12-slim@sha256:[0-9a-f]{64}", froms[0])
    comment = DOCKERFILE[: DOCKERFILE.index("FROM ")].rsplit("\n\n", 1)[-1]
    assert re.search(r"\b20\d\d-\d\d-\d\d\b", comment), "the digest's date"
    assert "docker buildx imagetools inspect python:3.12-slim" in comment, "how to update it"


def test_the_default_isabelle_version_has_both_tarballs_checksums() -> None:
    version = re.search(r"^ARG ISABELLE_VERSION=(\S+)$", DOCKERFILE, re.M).group(1)
    checksums = _checksums()
    for tarball in (f"{version}_linux.tar.gz", f"{version}_linux_arm.tar.gz"):
        assert tarball in checksums, tarball


def test_the_download_is_checked_before_it_is_unpacked() -> None:
    run = DOCKERFILE[DOCKERFILE.index("COPY deploy/isabelle_mirrors.txt") :]
    run = run[: run.index("\n\n")]
    assert "deploy/isabelle_checksums.txt" in run.split("\n", 1)[0]
    assert run.index("sha256sum -c") < run.index('tar -xf "$TARBALL"')
    assert run.count("exit 1") == 2, "a missing line and a mismatch both stop the build"
