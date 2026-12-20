"""Check a configured report template handoff without installing anything."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat


ARCHIVE_LIMIT = 128 * 1024 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")


def valid_version(value):
    return type(value) is int and 1 <= value < 2**31


def _regular(info):
    return (stat.S_ISREG(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def open_regular(path):
    listed = path.lstat()
    if not _regular(listed):
        raise ValueError("Expected a regular file")
    with path.open("rb") as stream:
        actual = os.fstat(stream.fileno())
        if not _regular(actual) or not os.path.samestat(listed, actual):
            raise ValueError("Unexpected file identity")
        yield stream, actual.st_size


def _unique_object(values):
    result = dict(values)
    if len(result) != len(values):
        raise ValueError("Duplicate manifest fields")
    return result


def parse_manifest(data):
    if len(data) > 16384:
        raise ValueError("Oversized handoff manifest")
    record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 1:
        raise ValueError("Unsupported handoff schema")
    versions = record.get("package_version"), record.get("website_version")
    if not all(map(valid_version, versions)):
        raise ValueError("Invalid handoff versions")
    name = f"DPTK-NAS-UI-v{versions[0]}.zip"
    size = record.get("bytes")
    if record.get("zip") != name or type(size) is not int or not 0 < size <= ARCHIVE_LIMIT:
        raise ValueError("Invalid archive metadata")
    for field in ("sha256", "site_app_sha256"):
        digest = record.get(field)
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("Invalid archive digest")
    changes = record.get("changes")
    if (not isinstance(changes, list) or not 1 <= len(changes) <= 12
            or any(not isinstance(line, str) or not 1 <= len(line) <= 200
                   or not line.isprintable() for line in changes)):
        raise ValueError("Invalid change summary")
    return record


def _manifest(directory):
    with open_regular(directory / "latest.json") as (stream, _):
        return parse_manifest(stream.read(16385))


def check_update(folder, current_version):
    if not valid_version(current_version):
        return {"status": "invalid"}
    try:
        record = _manifest(Path(folder))
        result = {key: record[key] for key in ("package_version", "website_version")}
        if result["package_version"] <= current_version:
            return dict(result, status="up_to_date")
        with open_regular(Path(folder) / record["zip"]) as (stream, size):
            if size != record["bytes"]:
                raise ValueError("Archive size mismatch")
            # Read at most the advertised bytes plus one check for growth.
            digest = sha256()
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise ValueError("Archive ended early")
                digest.update(chunk)
                remaining -= len(chunk)
            if stream.read(1) or digest.hexdigest() != record["sha256"]:
                raise ValueError("Archive integrity mismatch")
        return dict(result, status="update_available", changes=record["changes"])
    except FileNotFoundError:
        return {"status": "missing"}
    except OSError:
        return {"status": "unavailable"}
    except (ValueError, RecursionError):
        return {"status": "invalid"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="configured handoff folder")
    parser.add_argument("current_version", type=int, help="installed package version")
    args = parser.parse_args()
    print(json.dumps(check_update(args.folder, args.current_version)))


if __name__ == "__main__":
    main()
