#!/usr/bin/env python3
"""Verify installed native extension/library bytes against wheel RECORD hashes."""
import base64
import hashlib
import importlib.metadata
import re

checked = 0
failures = []
for distribution in importlib.metadata.distributions():
    for entry in distribution.files or ():
        if not re.search(r"\.(?:so(?:\..*)?|dylib|dll|pyd|node)$", entry.name, re.I):
            continue
        path = entry.locate()
        if not path.is_file() or entry.hash is None:
            failures.append(f"{distribution.metadata['Name']}: {entry}: missing file or RECORD hash")
            continue
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, entry.hash.mode).digest()
        actual = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        if actual != entry.hash.value:
            failures.append(f"{distribution.metadata['Name']}: {entry}: RECORD hash mismatch")
        checked += 1
if failures:
    raise SystemExit("\n".join(failures))
if not checked:
    raise SystemExit("No native libraries verified; check the target environment.")
print(f"Verified {checked} native library RECORD hashes.")
