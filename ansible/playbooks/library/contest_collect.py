#!/usr/bin/python
"""Pack a path on a contestant machine into a gzipped tar archive."""

DOCUMENTATION = r"""
module: contest_collect
short_description: Pack a path on a contestant machine into a gzipped tar archive
description:
  - Opens every directory on the way to I(path) without following symbolic
    links and refuses I(path) if one of them, or I(path) itself, is a
    symbolic link. Otherwise a contestant could point the collection, which
    runs as root, at files only root may read.
  - Runs GNU tar from the directory it opened, so swapping a directory for a
    link after the check changes nothing. tar stores symbolic links inside
    I(path) as links, never what they point to, and stays on the filesystem
    I(path) is on.
  - Writes the archive into a new directory under /var/tmp that only
    I(owner) can read, so fetch can copy it without become; fetch with
    become reads the whole file into memory.
options:
  path:
    description: Absolute path of the directory or file to pack.
    type: str
    required: true
  owner:
    description: User to hand the archive to, normally the SSH login.
    type: str
    required: true
"""

RETURN = r"""
state:
  description: C(collected), or C(missing) when I(path) or a directory above it does not exist.
  type: str
archive:
  description: Path of the archive, when collected.
  type: str
tmpdir:
  description: Directory holding the archive; remove it once fetched.
  type: str
warnings_from_tar:
  description: What tar printed, such as files that changed while it read them.
  type: list
"""

import errno
import os
import pwd
import shutil
import stat
import subprocess
import tempfile

from ansible.module_utils.basic import AnsibleModule


class RefusedPath(Exception):
    pass


def describe(name, dir_fd, shown):
    """Say why a component that failed to open as a directory was refused."""
    try:
        mode = os.lstat(name, dir_fd=dir_fd).st_mode
    except OSError as error:
        return "%s cannot be read: %s" % (shown, error.strerror)
    if stat.S_ISLNK(mode):
        return "%s is a symbolic link" % shown
    return "%s is not a directory" % shown


def open_parent(path):
    """Open the directory holding the last component of path.

    Returns (fd, last component). Raises FileNotFoundError when a directory
    on the way is missing and RefusedPath when one is a symbolic link or not
    a directory.
    """
    parts = [part for part in path.split("/") if part]
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    shown = ""
    try:
        for part in parts[:-1]:
            shown += "/" + part
            try:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise RefusedPath(describe(part, fd, shown))
                raise
            os.close(fd)
            fd = next_fd
    except BaseException:
        os.close(fd)
        raise
    return fd, parts[-1]


def main():
    module = AnsibleModule(
        argument_spec=dict(
            path=dict(type="str", required=True),
            owner=dict(type="str", required=True),
        ),
        supports_check_mode=False,
    )
    path = module.params["path"]
    if not path.startswith("/") or path.rstrip("/") == "" or any(
            part in (".", "..") for part in path.split("/")):
        module.fail_json(msg="path must be absolute, below / and without . or .. components: %s" % path)
    try:
        owner = pwd.getpwnam(module.params["owner"])
    except KeyError:
        module.fail_json(msg="No such user: %s" % module.params["owner"])

    try:
        parent_fd, name = open_parent(path)
    except FileNotFoundError:
        module.exit_json(changed=False, state="missing")
    except RefusedPath as error:
        module.fail_json(msg="Refusing to collect %s: %s." % (path, error))

    tmpdir = None
    try:
        try:
            mode = os.lstat(name, dir_fd=parent_fd).st_mode
        except FileNotFoundError:
            module.exit_json(changed=False, state="missing")
        if stat.S_ISLNK(mode):
            module.fail_json(msg="Refusing to collect %s: it is a symbolic link." % path)
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            module.fail_json(msg="Refusing to collect %s: it is neither a directory nor a file." % path)

        tmpdir = tempfile.mkdtemp(prefix="contest-collect-", dir="/var/tmp")
        archive = os.path.join(tmpdir, "files.tar.gz")
        # /proc/self/fd/N in tar's own process is the directory opened above.
        command = ["tar", "--create", "--gzip", "--file", archive,
                   "--directory", "/proc/self/fd/%d" % parent_fd,
                   "--one-file-system", "--numeric-owner", "--format=posix", "--sort=name",
                   "--", name]
        result = subprocess.run(command, pass_fds=(parent_fd,), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True)
        tar_output = [line for line in (result.stdout + result.stderr).splitlines() if line]
        # 1 means some files changed while tar read them; 2 is a fatal error.
        if result.returncode not in (0, 1):
            module.fail_json(msg="tar failed with exit status %d" % result.returncode,
                             warnings_from_tar=tar_output)

        os.chmod(archive, 0o600)
        os.chown(archive, owner.pw_uid, owner.pw_gid)
        os.chown(tmpdir, owner.pw_uid, owner.pw_gid)
    except BaseException:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    finally:
        os.close(parent_fd)

    module.exit_json(changed=False, state="collected", archive=archive, tmpdir=tmpdir,
                     warnings_from_tar=tar_output)


if __name__ == "__main__":
    main()
