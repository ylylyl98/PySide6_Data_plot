"""Verify and install signed report templates without running handoff code."""
from __future__ import annotations

import argparse
from base64 import b64decode, b64encode
from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import BadZipFile, ZipFile

from .check_update import ARCHIVE_LIMIT, DIGEST, open_regular, parse_manifest, valid_version


MIN_VERSION = 17
MEMBERS = ("index.html", "app.js", "app.css", "offline.js")
MANIFEST_LIMIT = 16384
MEMBER_LIMIT = 4 << 20
SIGNATURE_SIZE = 384
KEY_NAME = "DPTK-NAS-UI-public.der"
_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)")


class Rejected(ValueError):
    """Invalid, untrusted or incompatible template release."""


@dataclass(frozen=True)
class Release:
    version: int
    website: int
    digest: str
    ui_version: str | None = None

    @classmethod
    def from_manifest(cls, manifest):
        return cls(manifest["package_version"], manifest["website_version"], manifest["sha256"],
                   manifest.get("ui_version"))

    @property
    def name(self):
        return f"DPTK-NAS-UI-v{self.version}"


def store_path():
    from .library import configuration_path
    return configuration_path().parent / "report-template-cache"


def _read(path, limit):
    with open_regular(path) as (stream, size):
        if size > limit:
            raise Rejected("File exceeds its size limit")
        data = stream.read(limit + 1)
    if len(data) != size:
        raise Rejected("File changed during the read")
    return data


@lru_cache(maxsize=4)
def _public_key(key_der, expected):
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_der_public_key,
    )
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

    if (not isinstance(expected, str) or not DIGEST.fullmatch(expected)
            or sha256(key_der).hexdigest() != expected):
        raise Rejected("Public key fingerprint did not match")
    try:
        key = load_der_public_key(key_der)
    except (ValueError, TypeError) as error:
        raise Rejected("Invalid SPKI public key") from error
    if (not isinstance(key, RSAPublicKey) or key.key_size != 3072
            or key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo) != key_der):
        raise Rejected("Expected a canonical RSA-3072 SPKI public key")
    return key


def _trust(store):
    value = json.loads(_read(store / "trust.json", 4096))
    trust = (b64decode(value["public_key"], validate=True), value["fingerprint"])
    _public_key(*trust)
    if not isinstance(value["handoff"], str) or not Path(value["handoff"]).is_absolute():
        raise Rejected("Expected an absolute handoff directory")
    return trust, Path(value["handoff"])


def enroll(store, key_path, fingerprint, handoff):
    """Pin an independently verified key, with no automatic key rotation."""
    from .library import locked
    from .project import encode, write

    data = _read(key_path, 4096)
    fingerprint = fingerprint.strip().lower()
    _public_key(data, fingerprint)
    if not handoff.is_absolute():
        raise Rejected("Expected an absolute handoff directory")
    path = store / "trust.json"
    value = dict(public_key=b64encode(data).decode("ascii"), fingerprint=fingerprint, handoff=str(handoff))
    with locked(store / "state.json"):
        if path.exists():
            if json.loads(_read(path, 4096)) != value:
                raise Rejected("This installation is already pinned to a publisher and handoff")
            return
        write(path, encode(value), create=True)


def _signed_manifest(data, signature, key):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    if len(signature) != SIGNATURE_SIZE or data.startswith(b"\xef\xbb\xbf"):
        raise Rejected("Invalid signature or manifest encoding")
    try:
        key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as error:
        raise Rejected("Manifest signature could not be verified") from error
    manifest = parse_manifest(data)
    ui_version = manifest.get("ui_version")
    if ui_version is not None and (not isinstance(ui_version, str)
                                   or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", ui_version)):
        raise Rejected("Invalid UI version")
    ui_digest = manifest.get("ui_digest")
    if ui_digest is not None and (not isinstance(ui_digest, str) or not DIGEST.fullmatch(ui_digest)):
        raise Rejected("Invalid UI digest")
    return manifest


def runtime_files(data):
    """Extract only named runtime members into memory."""
    result = {}
    seen = set()
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 2048:
            raise Rejected("Too many archive members")
        for member in entries:
            name = member.orig_filename
            parts = name.rstrip("/").split("/")
            if (not name or "\\" in name or ":" in name or any(
                    not part or part in (".", "..") or part != part.rstrip(". ")
                    or _RESERVED.match(part) for part in parts)
                    or any(ord(char) < 32 for char in name)
                    or name.casefold().rstrip("/") in seen
                    or stat.S_ISLNK(member.external_attr >> 16)):
                raise Rejected("Unsafe archive member name or type")
            seen.add(name.casefold().rstrip("/"))
            path = PurePosixPath(name)
            if path.parent == PurePosixPath("offline") and path.name in MEMBERS:
                if not 0 < member.file_size <= MEMBER_LIMIT or member.is_dir():
                    raise Rejected("Invalid runtime member")
                result[path.name] = archive.read(member).decode("utf-8").replace("\r\n", "\n")
    if result.keys() != set(MEMBERS):
        raise Rejected("Archive is missing offline runtime members")
    return result


def _release(value):
    if value is None:
        return None
    release = Release(**value)
    if (not valid_version(release.version) or release.version < MIN_VERSION
            or not valid_version(release.website)
            or not isinstance(release.digest, str) or not DIGEST.fullmatch(release.digest)):
        raise Rejected("Invalid cached release identity")
    return release


def _state(store):
    try:
        state = json.loads(_read(store / "state.json", 4096))
    except FileNotFoundError:
        return dict(active=None, previous=None, highest=None, paused=False)
    if (not isinstance(state, dict) or set(state) != {"active", "previous", "highest", "paused"}
            or type(state["paused"]) is not bool):
        raise Rejected("Invalid template cache state")
    highest = _release(state["highest"])
    for slot in ("active", "previous"):
        release = _release(state[slot])
        if release and (highest is None or release.version > highest.version
                        or release.version == highest.version and release != highest):
            raise Rejected("Inconsistent template cache state")
    return state


def _archive_bytes(path, release, size):
    data = _read(path, ARCHIVE_LIMIT)
    if len(data) != size or sha256(data).hexdigest() != release.digest:
        raise Rejected("Archive integrity check failed")
    return data


def _paths(store, release):
    folder = store / f"v{release.version}"
    if folder.is_symlink() or folder.is_junction():
        raise Rejected("Linked template cache directory")
    return tuple(folder / (release.name + suffix) for suffix in (".zip", ".json", ".json.sig"))


@lru_cache(maxsize=3)
def _load_cached(archive, record, signature, release, trust, _stamp):
    manifest = _signed_manifest(_read(record, MANIFEST_LIMIT), _read(signature, SIGNATURE_SIZE),
                                _public_key(*trust))
    if Release.from_manifest(manifest) != release:
        raise Rejected("Cached manifest does not describe the requested release")
    return runtime_files(_archive_bytes(archive, release, manifest["bytes"]))


def _cached(store, release, trust):
    paths = _paths(store, release)
    stats = [p.lstat() for p in paths]
    stamp = tuple((s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino) for s in stats)
    return _load_cached(*paths, release, trust, stamp)


_FAILURES = (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError, BadZipFile, NotImplementedError)


def cached_templates(store=None):
    """Yield locally reverified active and previous runtimes, in that order."""
    store = store if store is not None else store_path()
    try:
        state = _state(store)
        if not (state["active"] or state["previous"]):
            return
        trust, _ = _trust(store)
    except _FAILURES:
        return
    for slot in ("active", "previous"):
        if state[slot]:
            try:
                release = _release(state[slot])
                resources = _cached(store, release, trust)
            except _FAILURES:
                continue
            yield release, resources


def _decision(state, release):
    if state["paused"]:
        return "paused"
    highest = _release(state["highest"])
    if highest and (release.version < highest.version
                    or release.version == highest.version and release != highest):
        return "rollback_rejected"
    return None


def sync(store, *, probe=None):
    from .unified import validate_runtime

    outcome = _sync(store, probe=probe)
    for release, runtime in cached_templates(store):
        try:
            validate_runtime(runtime)
        except _FAILURES:
            continue
        outcome.update(package_version=release.version, website_version=release.website,
                       ui_version=release.ui_version)
        break
    return outcome


def _sync(store, *, probe):
    """Verify the handoff and publish one atomic state change in the local cache."""
    from .library import locked
    from .project import encode, write
    from .unified import validate_runtime

    state_file = store / "state.json"
    try:
        trust, folder = _trust(store)
    except FileNotFoundError:
        return {"status": "not_enrolled"}
    except _FAILURES:
        return {"status": "unconfirmed"}
    try:
        state = _state(store)
        if state["paused"]:
            return {"status": "paused"}
        source = _read(folder / "latest.json", MANIFEST_LIMIT)
        # Parse only to locate the fixed-name detached signature; trust comes from verification.
        version = parse_manifest(source)["package_version"]
        signature = _read(folder / f"DPTK-NAS-UI-v{version}.json.sig", SIGNATURE_SIZE)
        manifest = _signed_manifest(source, signature, _public_key(*trust))
        release = Release.from_manifest(manifest)
        if release.version < MIN_VERSION:
            return {"status": "rollback_rejected"}
        decision = _decision(state, release)
        if decision:
            return {"status": decision}
        if _release(state["active"]) == release:
            try:
                validate_runtime(_cached(store, release, trust))
            except _FAILURES:
                pass
            else:
                return {"status": "up_to_date"}
        data = _archive_bytes(folder / manifest["zip"], release, manifest["bytes"])
        resources = runtime_files(data)
        validate_runtime(resources)
        if probe is not None:
            probe(resources)
        with locked(state_file):
            state = _state(store)
            decision = _decision(state, release)
            if decision:
                return {"status": decision}
            if _release(state["active"]) == release:
                try:
                    validate_runtime(_cached(store, release, trust))
                except _FAILURES:
                    pass
                else:
                    return {"status": "up_to_date"}
            # Record local files first. Readers switch only after state.json is replaced.
            paths = _paths(store, release)
            paths[0].parent.mkdir(exist_ok=True)
            for path, content in zip(paths, (data, source, signature), strict=True):
                write(path, content)
            active = asdict(release)
            if active != state["active"]:
                state["previous"] = state["active"]
            state.update(active=active, highest=active)
            write(state_file, encode(state))
        return {"status": "installed", "changes": manifest["changes"]}
    except FileNotFoundError:
        return {"status": "unavailable"}
    except _FAILURES:
        return {"status": "rejected"}


def select_previous(store, *, resume=False):
    from .library import locked
    from .project import encode, write

    path = store / "state.json"
    with locked(path):
        state = _state(store)
        if not resume and not state["paused"]:
            state.update(active=state["previous"], previous=None)
        state["paused"] = not resume
        write(path, encode(state))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--enroll", nargs=3, metavar=("DER", "FINGERPRINT", "HANDOFF"))
    action.add_argument("--sync", action="store_true")
    action.add_argument("--rollback", action="store_true")
    action.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    store = store_path()
    try:
        if args.enroll:
            key, fingerprint, shared = args.enroll
            enroll(store, Path(key), fingerprint, Path(shared))
        elif args.sync:
            from .template_update import sync_templates
            print(json.dumps(asdict(sync_templates())))
        else:
            select_previous(store, resume=args.resume)
    except _FAILURES:
        parser.exit(1, "Could not change the local template trust or selection.\n")


if __name__ == "__main__":
    main()
