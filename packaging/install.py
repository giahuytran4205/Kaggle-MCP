"""Install the bundled wheel in a per-user environment and connect Codex."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


def install_location():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "kaggle-extend-api" / "venv"


def main():
    if sys.version_info < (3, 11):
        sys.exit("Python 3.11 or newer is required. See INSTALL.md.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="kaggle", help="Codex MCP server name")
    parser.add_argument("--install-dir", type=Path, default=install_location(),
                        help="location of the dedicated Python virtual environment")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.name):
        parser.error("--name may contain only letters, digits, hyphens and underscores")

    bundle = Path(__file__).resolve().parent
    wheels = list(bundle.glob("kaggle_extend_api-*-py3-none-any.whl"))
    if len(wheels) != 1:
        sys.exit("Extract the entire release ZIP. The installer needs exactly one bundled wheel.")

    env_dir = args.install_dir.expanduser().resolve()
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if env_dir.exists() and any(env_dir.iterdir()) and not (env_dir / "pyvenv.cfg").is_file():
        sys.exit("The install directory is not an empty directory or a Python virtual environment.")
    if not python.is_file():
        print(f"Creating Python environment at {env_dir}", flush=True)
        created = subprocess.run([sys.executable, "-I", "-m", "venv", str(env_dir)])
        if created.returncode:
            sys.exit("Could not create the Python environment. On Debian/Ubuntu install python3-venv.")

    print("Installing Kaggle Extend API and MCP", flush=True)
    # ensurepip also repairs a venv left incomplete by a previous failed install.
    if subprocess.run([str(python), "-I", "-m", "pip", "--version"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        subprocess.run([str(python), "-I", "-m", "ensurepip"], check=True)
    subprocess.run([str(python), "-I", "-m", "pip", "install", str(wheels[0]), "tomlkit>=0.13"],
                   check=True)
    subprocess.run([str(python), "-I", "-m", "kaggle_extend_api.cli", "--help"],
                   stdout=subprocess.DEVNULL, check=True)

    # Keep the venv path as written. Resolving its python symlink on Linux would
    # register the base interpreter instead of the installed virtual environment.
    subprocess.run(
        [str(python), "-I", str(bundle / "register_codex.py"), args.name, str(python)],
        check=True,
    )
    print("Open a new Codex chat or restart Codex, then ask it to log in to Kaggle.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("Installation did not complete. See the output above and INSTALL.md.")
