# Kaggle MCP

Create Kaggle notebooks, attach competition inputs, run code in interactive
sessions, and exchange files from an MCP client. The server uses the Kaggle SDK
and Jupyter's session APIs. It runs locally over stdio.

## Install

Requires Python 3.11 or later. Install from a checkout in an activated virtual
environment, then register the server with Codex.

```sh
python -m pip install .
codex mcp add kaggle -- kaggle-ext mcp
```

Use the absolute path to `kaggle-ext` if Codex uses a different PATH. For other
MCP clients and the Windows/Linux installer, see the [installation guide](docs/install.md).

## Connect an account

```text
kaggle_accounts(action="login", account="research")
kaggle_accounts(action="status", account="research")
```

Complete Kaggle OAuth in your browser. The MCP server stores a separate grant
for each account alias and refreshes it automatically. Use `kaggle_accounts`
to list accounts or change the default. Session and job handles select their
own account. The `default` alias can share credentials with the Kaggle CLI.

The OAuth grant authorizes the API. A separate browser profile may still ask
you to sign in when you open Kaggle's website. The OAuth callback must be
reachable at localhost on the MCP host.

## Prepare and open a notebook

```text
kaggle_notebook_config(action="create", account="research", slug="competition-training",
                       competitions=["competition-slug"], accelerator="rtx-pro-6000",
                       internet=false)

kaggle_open(account="research", slug="owner/competition-training", mode="create",
            accelerator="rtx-pro-6000", internet=false, strict_accelerator=true,
            require_competitions=["competition-slug"], wait=0)
```

Accept any required competition rules on Kaggle before attaching the input.
`kaggle_notebook_config` creates a private Python notebook and uses Quick Save
without running it. Pass `source_path` to save a local `.ipynb`, or use
`action="update"` to add competition inputs to a saved notebook while preserving
its existing inputs. Updates use the latest saved version as their starting
point. Save any browser edits and stop active sessions before updating. Inspect
the returned `slug`, `version`, and `verified` fields before opening compute.
[Kaggle notebook metadata](https://github.com/Kaggle/kaggle-cli/blob/main/docs/kernels_metadata.md)

Kaggle controls accelerator eligibility and quotas. `strict_accelerator`
checks the actual device after startup. `require_competitions` checks the
requested mounts. A mismatch fails the open job and stops any session that
call allocated. `mode="connect"` connects to existing compute, and
`mode="auto"` attempts reuse before allocation.

## Run and transfer

```text
kaggle_run(session="<session>", code="print('ready', flush=True)", wait=0)
kaggle_job(id="<job>", action="logs", offset=0, wait=20)
kaggle_transfer(direction="download", session="<session>",
                path="outputs/model.bin", local="/path/to/model.bin", wait=0)
kaggle_stop(session="<session>")
```

Use the returned log cursor as the next offset. Check job status before
starting dependent work. Session IDs can be used to reconnect after an MCP
restart. Job history is kept in memory.

`kaggle_transfer` supports chunked Jupyter uploads and binary downloads with
Internet off. For Internet-enabled sessions, it can also stream in either
direction through an HTTPS storage relay. See the [transfer guide](docs/transfers.md).

| Tool | Purpose |
| --- | --- |
| `kaggle_accounts` | Sign in, inspect, select, or remove an account |
| `kaggle_notebooks` and `kaggle_notebook_config` | Find, create, and configure notebooks |
| `kaggle_open`, `kaggle_status`, `kaggle_quota`, and `kaggle_stop` | Manage sessions and check quota |
| `kaggle_run` and `kaggle_job` | Execute code and follow logs, traces, or interruption |
| `kaggle_shell` | Run a separate Bash command while a cell is busy |
| `kaggle_files` and `kaggle_transfer` | Manage files and transfer large artifacts |
| `kaggle_notebook` | Read and edit individual notebook cells |

Python callers can use `KaggleAgent`, `KaggleSessionClient`, or `JupyterTools`.
The CLI also provides account, session, and Jupyter commands. Run
`kaggle-ext --help` for available commands.

## Repository

- `src/kaggle_extend_api/` contains the MCP server, Python client, and CLI.
- `tests/` contains the offline regression suite.
- `scripts/smoke/` contains opt-in live checks. `scripts/release/` builds the installer.
- `docs/` contains installation, transfer, and [testing guidance](docs/testing.md).

Licensed under [Apache 2.0](LICENSE).

## Local dashboard

Run `kaggle-dashboard` from the installed environment. Open a cached session
or enter its numeric ID. Monitor kernels, inspect calls and cells across
accounts, or open interactive Bash. For a one-off check during training use
`kaggle_shell(session="<handle>", command="nvidia-smi")`.

See [Dashboard and shell](docs/dashboard.md) for access, privacy, and limits.
