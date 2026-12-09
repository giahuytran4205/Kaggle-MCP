"""Build the wheel and ZIP installer from the current Python environment."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


RELEASE = Path(__file__).resolve().parent
ROOT = RELEASE.parents[1]
INSTALLER_FILES = ("install.cmd", "install.sh", "install.py", "register_codex.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    dest = parser.parse_args().out_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as build_dir:
        subprocess.run(
            [sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", build_dir],
            cwd=ROOT, check=True,
        )
        wheel, = Path(build_dir).glob("kaggle_extend_api-*-py3-none-any.whl")
        version = wheel.name.split("-")[1]
        prefix = f"kaggle-extend-api-{version}"
        bundle = dest / f"{prefix}-windows-linux.zip"
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in INSTALLER_FILES:
                archive.write(RELEASE / "installer" / name, f"{prefix}/{name}")
            archive.write(ROOT / "docs/install.md", f"{prefix}/INSTALL.md")
            for doc in sorted((ROOT / "docs").glob("*.md")):
                archive.write(doc, f"{prefix}/docs/{doc.name}")
            for path in (ROOT / "README.md", ROOT / "LICENSE", wheel):
                archive.write(path, f"{prefix}/{path.name}")

    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    bundle.with_suffix(".zip.sha256").write_text(f"{digest}  {bundle.name}\n", encoding="ascii")
    print(bundle)


if __name__ == "__main__":
    main()
