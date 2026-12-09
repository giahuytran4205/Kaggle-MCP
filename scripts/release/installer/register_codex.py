"""Register this installation with Codex Desktop or CLI."""

from collections.abc import MutableMapping
import os
from pathlib import Path
import sys
import tempfile

import tomlkit


def register(name, python):
    config_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    config = (config_dir / "config.toml").resolve()
    try:
        original = config.read_bytes()
    except FileNotFoundError:
        original = b""
    try:
        document = tomlkit.parse(original.decode("utf-8"))
    except (UnicodeError, ValueError, tomlkit.exceptions.ParseError):
        sys.exit(f"Could not read TOML at {config}. Correct the file and rerun the installer.")

    servers = document.setdefault("mcp_servers", tomlkit.table())
    if not isinstance(servers, MutableMapping):
        sys.exit(f"Invalid mcp_servers setting in {config}.")

    command = str(Path(python).as_posix())
    arguments = ["-I", "-X", "utf8", "-m", "kaggle_extend_api.cli", "mcp"]
    if name in servers:
        entry = servers[name]
        if (isinstance(entry, MutableMapping)
                and os.path.normcase(entry.get("command", "")) == os.path.normcase(command)
                and entry.get("args") == arguments):
            print(f"Codex MCP '{name}' is already registered.")
            return
        sys.exit(f"Codex already has a server named '{name}'. "
                 "Use --name kaggle-extend or remove the old entry and rerun.")

    entry = tomlkit.inline_table() if isinstance(servers, tomlkit.items.InlineTable) else tomlkit.table()
    entry.update({"command": command, "args": arguments})
    servers[name] = entry
    config.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=config.parent, delete=False) as out:
            staged = Path(out.name)
            out.write(tomlkit.dumps(document).encode("utf-8"))
        if (config.read_bytes() if config.exists() else b"") != original:
            sys.exit(f"{config} changed during installation. Rerun the installer.")
        staged.replace(config)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)

    print(f"Registered Codex MCP '{name}' in {config}")


if __name__ == "__main__":
    try:
        register(*sys.argv[1:])
    except OSError as err:
        sys.exit(f"Could not write the Codex configuration: {err}")
