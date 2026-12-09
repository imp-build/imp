"""Write OCI layer and image archives with deterministic bytes.

The host tar is not used: its options are different on GNU and BSD systems.
Each entry has a zero mtime, numeric ownership, empty owner names, and a fixed
mode. Entries are sorted by name. This script uses only the standard library.

Usage:
    oci_tar.py layer OUT ROOT DEST MODE UID GID FILE...
    oci_tar.py archive OUT LAYOUT
"""

import os
import re
import sys
import tarfile

DIRECTORY_MODE = 0o755


def parse_mode(value):
    """Return the octal mode in value, or None when value is empty."""
    if value == "":
        return None
    if not re.fullmatch(r"[0-7]{1,4}", value):
        raise SystemExit(
            f"oci_tar: invalid mode {value!r}: use octal digits, for example 0755"
        )
    return int(value, 8)


def directory_info(name, uid, gid):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = DIRECTORY_MODE
    info.uid, info.gid = uid, gid
    return info


def write_entries(out, entries, uid, gid, tar_format):
    """Write entries, a map of archive name to source path, and their parent directories."""
    directories = set()
    for name in entries:
        parent = os.path.dirname(name)
        while parent and parent not in directories:
            directories.add(parent)
            parent = os.path.dirname(parent)
    names = sorted(directories | set(entries))
    with tarfile.open(out, "w", format=tar_format) as tar:
        for name in names:
            if name in directories:
                tar.addfile(directory_info(name, uid, gid))
                continue
            source, mode = entries[name]
            info = tarfile.TarInfo(name)
            info.uid, info.gid = uid, gid
            # Open the source to follow a symlink to its file, as cp does.
            with open(source, "rb") as f:
                stat = os.fstat(f.fileno())
                info.size = stat.st_size
                info.mode = mode if mode is not None else stat.st_mode & 0o755
                tar.addfile(info, f)


def layer(out, root, dest, mode, uid, gid, files):
    """Write the files below root as a layer at dest."""
    prefix = "" if root == "." else root + "/"
    entries = {}
    for path in files:
        if not path.startswith(prefix):
            raise SystemExit(f"oci_tar: {path} is not below the source root {root}")
        relative = path[len(prefix) :]
        name = f"{dest}/{relative}" if dest else relative
        entries[name] = (path, mode)
    write_entries(out, entries, uid, gid, tarfile.GNU_FORMAT)


def archive(out, layout):
    """Write the OCI layout directory as an image archive."""
    entries = {}
    for directory, _, names in os.walk(layout):
        for name in names:
            path = os.path.join(directory, name)
            entries[os.path.relpath(path, layout).replace(os.sep, "/")] = (path, 0o644)
    write_entries(out, entries, 0, 0, tarfile.PAX_FORMAT)


def main(argv):
    if len(argv) >= 7 and argv[0] == "layer":
        out, root, dest, mode, uid, gid, *files = argv[1:]
        layer(out, root, dest, parse_mode(mode), int(uid), int(gid), files)
    elif len(argv) == 3 and argv[0] == "archive":
        os.makedirs(os.path.dirname(argv[1]) or ".", exist_ok=True)
        archive(argv[1], argv[2])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
