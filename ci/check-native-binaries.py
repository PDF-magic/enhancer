#!/usr/bin/env python3
"""Reject unexpected native binaries committed to the source tree."""
import pathlib
import re
import subprocess

paths = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
unexpected = []
for raw in filter(None, paths):
    path = pathlib.Path(raw.decode("utf-8", errors="surrogateescape"))
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as stream:
        magic = stream.read(4)
    if (
        re.search(r"\.(?:so(?:\..*)?|dylib|dll|pyd|exe|node|wasm)$", path.name, re.I)
        or magic.startswith((b"\x7fELF", b"MZ"))
        or magic in (
            b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
            b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
            b"\x00asm",
        )
    ):
        unexpected.append(str(path))
if unexpected:
    raise SystemExit("Unexpected tracked native binaries:\n" + "\n".join(unexpected))
print("No unexpected tracked native binaries.")
