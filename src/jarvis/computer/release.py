"""Fetch NOCA's controllers for a target machine: one pinned version, and only with NVIDIA's valid signature.

The public key below was compared with ``security/service-package-signing-public.pub`` at the pinned commit. It
is kept here on purpose, because a key that comes from the same place as the archive proves nothing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import tarfile
import tempfile
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_public_key

from . import NOCA_COMMIT, NOCA_VERSION

SIGNING_KEY = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA9TBbuQpfpaO2wdItqGfxe3Q88shqgPD0wSCEMd0DQyw=
-----END PUBLIC KEY-----
"""
ARCHITECTURES = ("x86_64", "arm64")
LIMIT = 400 * 1024 * 1024


class ReleaseError(Exception):
    pass


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def verify(archive: Path, manifest: dict, architecture: str, key: bytes = SIGNING_KEY) -> dict:
    """Check signature, identity and content. Returns the signed statement."""
    public = load_pem_public_key(key)
    try:
        header = json.loads(_decode(manifest["protected"]))
        signed = f"{manifest['protected']}.{manifest['payload']}".encode("ascii")
        public.verify(_decode(manifest["signature"]), signed)
        statement = json.loads(_decode(manifest["payload"]))
    except InvalidSignature as exc:
        raise ReleaseError("The signature is not NVIDIA's signature for this file") from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise ReleaseError("The signature file cannot be read") from exc
    known = hashlib.sha256(public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    if header.get("alg") != "EdDSA" or header.get("kid") != f"sha256:{known}":
        raise ReleaseError("The file is signed with another key")
    artifact, build = statement.get("artifact", {}), statement.get("build", {})
    expected = {
        "name": archive.name,
        "version": NOCA_VERSION,
        "platform": "linux",
        "architecture": architecture,
        "size": archive.stat().st_size,
    }
    for field, value in expected.items():
        if artifact.get(field) != value:
            raise ReleaseError(f"The signed {field} is {artifact.get(field)!r} and not {value!r}")
    if build.get("source_commit") != NOCA_COMMIT:
        raise ReleaseError("The file was built from another commit than the pinned one")
    with archive.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != artifact.get("sha256"):
            raise ReleaseError("The content differs from the signed content")
    return statement


def fetch(folder: Path, architecture: str) -> Path:
    """Download, verify and unpack the controllers. Nothing is unpacked before the signature is checked."""
    name = f"noca-controllers-linux-{architecture}-v{NOCA_VERSION}.tar.gz"
    final = folder / f"{NOCA_VERSION}-linux-{architecture}"
    if (final / "VERIFIED").exists():
        return final
    folder.mkdir(parents=True, exist_ok=True)
    url = f"https://github.com/NVIDIA/NOCA/releases/download/v{NOCA_VERSION}/{name}"
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        archive = Path(temporary) / name
        with httpx.Client(follow_redirects=True, timeout=60) as http:
            manifest = http.get(f"{url}.manifest.json").raise_for_status().json()
            with http.stream("GET", url) as response, archive.open("wb") as file:
                response.raise_for_status()
                size = 0
                for block in response.iter_bytes():
                    size += len(block)
                    if size > LIMIT:
                        raise ReleaseError("The download is larger than any known release")
                    file.write(block)
        statement = verify(archive, manifest, architecture)
        unpacked = Path(temporary) / "unpacked"
        with tarfile.open(archive) as tar:
            tar.extractall(unpacked, filter="data")
        (unpacked / "VERIFIED").write_text(json.dumps(statement, indent=1) + "\n", "utf-8")
        if final.exists():
            shutil.rmtree(final)
        unpacked.rename(final)
    return final
