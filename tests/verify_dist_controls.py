"""After a clean manifest check, test two isolated copies without extracting files."""
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path


def expect_rejection(folder, reason, marker):
    result = subprocess.run(
        [sys.executable, "scripts/check_dist.py", str(folder)],
        capture_output=True, text=True, timeout=30,
    )
    if (result.returncode != 1 or not result.stderr.startswith(reason)
            or marker not in result.stderr):
        raise SystemExit(f"Expected rejection for {marker}, got {result.returncode}: "
                         f"{result.stderr[:300]}")
    print(f"PASS: checker rejected {marker}")


def main(dist):
    source, = dist.glob("llm_promote-*.tar.gz")
    wheel, = dist.glob("llm_promote-*.whl")
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        marker = ".wheel-check-ci/pyvenv.cfg"
        shutil.copyfile(wheel, folder / wheel.name)
        with tarfile.open(source, "r:gz") as original, tarfile.open(
            folder / source.name, "w:gz"
        ) as altered:
            for member in original:
                altered.addfile(member, original.extractfile(member))
            altered.addfile(tarfile.TarInfo(source.name[:-7] + "/" + marker))
        expect_rejection(folder, "Unexpected or missing source paths:", marker)

        shutil.copyfile(source, folder / source.name)
        marker = "llm_promote/unexpected-ci-file.txt"
        with zipfile.ZipFile(folder / wheel.name, "a") as altered:
            altered.writestr(marker, b"synthetic control")
        expect_rejection(folder, "Wheel manifest mismatch:", marker)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
