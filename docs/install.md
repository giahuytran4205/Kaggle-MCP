# Installation

Use Python 3.11 or later and a local MCP client that supports stdio.

## Windows and Linux installer

Extract the entire release ZIP and run `install.cmd` on Windows or
`sh install.sh` on Linux. The installer puts the bundled wheel in a dedicated
per-user Python environment and registers it with Codex as `kaggle`.
Open a new Codex chat or restart Codex to load the updated server.
On Debian or Ubuntu, install the distribution's `python3-venv` package if Python
cannot create the environment.

To choose another server name or install directory, run
`python install.py --help` from the extracted bundle.

## Other MCP clients

Install the Python package in a virtual environment, then configure your client
with the absolute path to its Python interpreter.

```json
{
  "mcpServers": {
    "kaggle": {
      "command": "/absolute/path/to/venv/bin/python",
      "args": ["-m", "kaggle_extend_api.cli", "mcp"]
    }
  }
}
```

On Windows the interpreter is under `Scripts/python.exe` in the environment.
Use the equivalent executable path for your platform.

## Account storage

Named OAuth profiles are stored under `~/.kaggle/extend/accounts`. Set
`KAGGLE_EXT_ACCOUNTS_DIR` to choose another location. The `default` profile uses
the Kaggle CLI OAuth file under `~/.kaggle` and also supports `KAGGLE_API_TOKEN`
or the legacy CLI credential file. Logging out of `default` removes the shared
OAuth grant from this machine. Stop compute explicitly before logging out.

Set `KAGGLE_EXT_AUTO_LOGIN=0` to disable automatic browser login. To initiate
OAuth manually, call `kaggle_accounts(action="login", launch_browser=false)`
and open the returned URL in a browser that can reach the MCP host's loopback
listener. Alternatively, run `kaggle-ext auth login --account research`.
