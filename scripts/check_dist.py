"""Run from the checkout root after building. Never extract the release files."""
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path


def require(condition, message):
    if not condition:
        raise SystemExit(message)


folder = Path(sys.argv[1])
tracked = set(subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0"))
tracked.discard("")
# Repository-only promotional assets are not distributed.
tracked.discard("benchmark-preview.png")
source, = folder.glob("llm_promote-*.tar.gz")
wheel, = folder.glob("llm_promote-*.whl")
root = source.name[:-7]
require(wheel.name == root + "-py3-none-any.whl", "Unexpected wheel name")
with tarfile.open(source, "r:gz") as archive:
    members = archive.getmembers()
    expected = {root + "/" + name for name in tracked | {"PKG-INFO"}}
    names = {m.name for m in members}
    require(len(names) == len(members) and all(m.isfile() for m in members),
            "Unexpected source member type or duplicate")
    require(names == expected, f"Unexpected or missing source paths: {sorted(names ^ expected)[:10]}")
with zipfile.ZipFile(wheel) as archive:
    names = archive.namelist()
    expected = {name[4:] for name in tracked if name.startswith("src/llm_promote/") and name.endswith(".py")}
    expected.update(root + ".dist-info/" + name for name in
                    ("METADATA", "WHEEL", "entry_points.txt", "licenses/LICENSE", "RECORD"))
    require(set(names) == expected and len(names) == len(expected),
            f"Wheel manifest mismatch: {sorted(set(names) ^ expected)[:10]}")
    require(archive.testzip() is None, "Wheel CRC failure")
print("PASS: source manifest matches tracked paths plus PKG-INFO. Wheel manifest and CRC verified.")
