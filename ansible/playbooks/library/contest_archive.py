#!/usr/bin/python
"""Read a collected archive on the controller and list what it holds."""

DOCUMENTATION = r"""
module: contest_archive
short_description: Read a collected archive on the controller and list what it holds
description:
  - Reads every member of the gzipped tar archive I(archive), which also
    checks it is complete, and counts the files, directories and links in
    it. Nothing is extracted.
  - With I(finalize_as), writes I(manifest), a JSON list of every member
    with its type, size, modification time and the SHA-256 of each file,
    then renames I(archive) to I(finalize_as). An interrupted fetch thus
    never leaves an archive under its final name.
  - With I(compare_with), checks instead that the archive is the one a
    manifest written by an earlier run describes, its SHA-256 and every
    member as listed, and returns I(matches) rather than failing when it
    cannot be read or does not match.
  - Run it on the controller, with delegate_to localhost.
options:
  archive:
    description: Path of the archive on the controller.
    type: path
    required: true
  finalize_as:
    description: Path to rename the archive to once read.
    type: path
  manifest:
    description: Path of the manifest to write. Required with I(finalize_as).
    type: path
  compare_with:
    description: Path of the manifest an earlier run wrote for I(archive).
    type: path
"""

RETURN = r"""
members:
  description: Number of members, directories and links included.
  type: int
files:
  description: Number of regular files.
  type: int
bytes:
  description: Total size of the regular files.
  type: int
top_names:
  description: The distinct first path components of the members.
  type: list
unsafe_names:
  description: Up to 20 members whose name is absolute or has a .. component, or whose hard link target does.
  type: list
matches:
  description: With I(compare_with), whether the archive reads to the end and has the SHA-256 and members the manifest gives.
  type: bool
mismatch:
  description: With I(compare_with), why the archive does not match, or an empty string.
  type: str
"""

import hashlib
import json
import os
import tarfile
import tempfile

from ansible.module_utils.basic import AnsibleModule

CHUNK = 1 << 20
SAMPLE_SIZE = 20


def is_unsafe(name):
    return name.startswith("/") or ".." in name.split("/")


def member_type(member):
    if member.isreg():
        return "file"
    if member.isdir():
        return "directory"
    if member.issym():
        return "symlink"
    if member.islnk():
        return "hardlink"
    return "other"


def sha256_of(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        digest.update(chunk)
    return digest.hexdigest()


def read_archive(path):
    entries, top_names, unsafe = [], [], []
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = member.name.rstrip("/") or member.name
            entry = {"path": name, "type": member_type(member), "size": member.size,
                     "mtime": member.mtime, "mode": "%04o" % member.mode}
            if member.isreg():
                entry["sha256"] = sha256_of(archive.extractfile(member))
            if member.issym() or member.islnk():
                entry["link"] = member.linkname
            entries.append(entry)
            top = name.lstrip("/").split("/", 1)[0]
            if top not in top_names:
                top_names.append(top)
            if is_unsafe(name) or (member.islnk() and is_unsafe(member.linkname)):
                unsafe.append(name)
    return entries, top_names, unsafe


def write_atomically(path, text):
    directory = os.path.dirname(path) or "."
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".manifest-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def compare(path, manifest_path):
    """Say why the archive at path is not the one the manifest describes, or ''."""
    try:
        with open(manifest_path) as stream:
            manifest = json.load(stream)
        expected, listed = manifest["archive_sha256"], manifest["members"]
    except FileNotFoundError:
        return "its manifest %s is missing" % manifest_path
    except (OSError, ValueError, KeyError, TypeError) as error:
        return "its manifest %s cannot be read: %s" % (manifest_path, error)
    try:
        entries, _, _ = read_archive(path)
        with open(path, "rb") as stream:
            actual = sha256_of(stream)
    except (OSError, tarfile.TarError, EOFError) as error:
        return "it cannot be read: %s" % error
    if actual != expected:
        return "its SHA-256 is %s, not %s as its manifest says" % (actual, expected)
    # Each member's type, size, mode, times and SHA-256 must match too, so an
    # edited archive does not pass for collected by fixing the one hash.
    if entries != listed:
        by_path = {entry.get("path"): entry for entry in (listed if isinstance(listed, list) else [])
                   if isinstance(entry, dict)}
        changed = [entry["path"] for entry in entries if by_path.get(entry["path"]) != entry]
        return "%s differs from its manifest" % (changed[0] if changed else "the list of members")
    return ""


def main():
    module = AnsibleModule(
        argument_spec=dict(
            archive=dict(type="path", required=True),
            finalize_as=dict(type="path"),
            manifest=dict(type="path"),
            compare_with=dict(type="path"),
        ),
        required_together=[("finalize_as", "manifest")],
        mutually_exclusive=[("compare_with", "finalize_as")],
        supports_check_mode=True,
    )
    path = module.params["archive"]
    if module.params["compare_with"]:
        mismatch = compare(path, module.params["compare_with"])
        module.exit_json(changed=False, matches=not mismatch, mismatch=mismatch)
    try:
        entries, top_names, unsafe = read_archive(path)
        with open(path, "rb") as stream:
            archive_sha256 = sha256_of(stream)
    except (OSError, tarfile.TarError, EOFError) as error:
        module.fail_json(msg="Cannot read %s: %s" % (path, error))

    files = [entry for entry in entries if entry["type"] == "file"]
    result = dict(changed=False, members=len(entries), files=len(files),
                  bytes=sum(entry["size"] for entry in files), top_names=top_names,
                  unsafe_names=unsafe[:SAMPLE_SIZE], archive_sha256=archive_sha256)

    final = module.params["finalize_as"]
    if final and not module.check_mode:
        manifest = {"archive": os.path.basename(final), "archive_sha256": archive_sha256,
                    "members": entries}
        write_atomically(module.params["manifest"], json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
        os.replace(path, final)
        result["changed"] = True
    module.exit_json(**result)


if __name__ == "__main__":
    main()
