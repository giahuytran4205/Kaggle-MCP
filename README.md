# kaggle-extend-api

Extended Kaggle API for **interactive notebook sessions** — the editable,
run-as-you-go kind the Kaggle web editor uses, *not* "Save Version" batch runs —
built on Kaggle's official public API (`kagglesdk`), with native persistence
settings available through the web RPC used by Kaggle's editor.

## What it does

| Capability | How |
|---|---|
| Create an interactive session (CPU/GPU/TPU, internet on/off, pinned docker image) | `CreateKernelSession` → long-running `Operation` |
| **Get the live Kaggle Jupyter server URL** | poll the operation → `response.jupyterUrl` + `response.tokenizedJupyterUrl` |
| Stop a session | `CancelKernelSession` |
| Use the session (tools) | full jupyter-server API through the signed proxy URL: execute code over websocket, manage kernels, upload/download/delete files |
| **Edit notebooks inside the session** | jupyter contents API (`type=notebook`): read/write full nbformat JSON, list/get/set/append/delete cells |
| Native persistence settings | `get_persistence` / `set_persistence`: none, files, variables, variables_and_files; changing the mode requires web authentication |
| File snapshots | download the working directory and restore it into a new session independently of native persistence |
| Keep the session alive without a browser | session lives server-side; `keepalive` beats the idle timer by executing a no-op |
| Session status, GPU/TPU quota, execution-log streaming | `GetKernelSessionStatus`, `GetAcceleratorQuotaStatistics`, `/v1/kernels/logs/stream/{owner}/{slug}` |
| **Every kagglesdk feature in the CLI** | `kaggle-ext raw service.path.method --args '{...}'` — generic dispatcher over all 23 kagglesdk service clients (152 methods): kernels, datasets, competitions, models, discussions, agents, benchmarks, search... |
| **MCP server** | `kaggle-ext mcp` — 9 stateful tools for agents; automatic session/URL handling and paged output |

The session is created and owned server-side by Kaggle — no browser needs to
stay open. The `jupyterUrl` (`https://kkb-production.jupyter-proxy.kaggle.net/k/<session_id>/<jwt>/proxy`)
carries its own auth (JWT in the path), so anything that speaks the jupyter
API/protocol can use it directly.

## Authentication (same as the kaggle CLI)

Resolution order:

1. `api_token=` argument / `KAGGLE_API_TOKEN` env var (bearer)
2. Explicit `username=` and `password=` arguments (basic auth)
3. `~/.kaggle/credentials.json` — written by `kaggle auth login` (new CLI); the
   access token is auto-refreshed from the refresh token
4. `~/.kaggle/kaggle.json` — classic `{"username","key"}` basic auth

Architecture note: the wire calls (endpoint bindings, request/response types)
and bearer/basic auth come from `kagglesdk`. The OAuth refresh cycle for
`~/.kaggle/credentials.json` (detect expiry → refresh → persist) is handled by
this package — `kagglesdk`'s HTTP layer alone does not auto-refresh those
tokens.

## Install

```bash
pip install -e .
```

Requires Python 3.10 or newer. The MCP server supports official SDK 1.x
(`FastMCP`) and 2.x (`MCPServer`).

## Sign in once, without an API key

```powershell
kaggle-ext auth login
```

This opens Kaggle OAuth in your normal Chrome profile (or the default browser
if Chrome is unavailable). Sign in and approve access on Kaggle; the local
callback automatically receives and verifies the authorization code, then
saves refreshable credentials to `~/.kaggle/credentials.json`, shared with
`kaggle auth login`. No extension, downloaded key, copied token, or notebook
browser tab is needed. Existing credentials are reused and OAuth access tokens
are refreshed five minutes before expiry.

The installed Codex MCP starts this flow automatically when a call has no
usable SDK credentials. It returns `authentication_pending` immediately so the
tool does not hang or corrupt stdio. After consent, poll `kaggle_status` until
`login.status` is `authenticated`, then retry the original call. You can also
start/reuse login with `kaggle_status(login=true)`. The MCP still has 9 tools.
Set `KAGGLE_EXT_AUTO_LOGIN=0` to disable automatic browser opening on headless
machines; explicit login remains available. Each pending flow expires after
five minutes and is reused across repeated calls.

`kaggle-ext auth login --force` signs in again. `--no-launch-browser` prints a
link for you to open while the command waits for its local callback. The
browser must reach localhost on the machine running the command. Programmatic
setup is available with `from kaggle_extend_api import login; login()`.
Manual `KAGGLE_API_TOKEN` and legacy keys remain optional compatibility inputs;
an explicit environment token keeps precedence over saved OAuth credentials.

OAuth uses the same `resources.admin:*` default scope as the official CLI.
It authenticates the public API; it does **not** provide the web session cookie
required by some editor RPCs, such as changing persistence. Use `auth web-auto`
for that separate setup. The MCP never starts another OAuth login merely
because a web-only RPC rejected an already initialized SDK client.

References: [Kaggle CLI authentication](https://github.com/Kaggle/kaggle-cli/blob/main/skills/references/auth.md)
and [Kaggle OAuth documentation](https://www.kaggle.com/docs/api).

## API for AI agents

Use `KaggleAgent` for everyday work. It remembers the active session, resolves
Jupyter URLs internally, and returns short task ids for long operations.

```python
from kaggle_extend_api import KaggleAgent

agent = KaggleAgent()
opened = agent.open("user/notebook")  # find/reconnect; create only if absence is confirmed
while opened.get("status") == "running":
    opened = agent.job(opened["job"], wait=20)
if opened.get("status") == "error":
    raise RuntimeError(opened["error"])  # includes code/message/next_action

reply = agent.run("print('hello from Kaggle')")
while reply["status"] == "running":
    reply = agent.job(reply["job"], wait=20)
print(reply.get("text", reply.get("error")))

agent.files("write", "example.txt", text="hello")  # no local staging file
print(agent.files("read", "example.txt"))
agent.stop()  # explicit; exiting the process does not stop compute
```

For a first session when discovery cannot confirm absence, explicitly request
`agent.open("user/notebook", mode="create")`. `mode="connect"` never creates.
Automatic mode uses saved session ids and Kaggle's account session list, then
checks the operation to obtain its signed URL. API-created ids are remembered
atomically in `~/.kaggle/kaggle_extend_api_sessions.json` (at most 100 notebook
entries, **ids only, no URLs/tokens**). Set `KAGGLE_EXT_SESSION_CACHE` to choose
another location. Disk failures are reported via `session.options.session_id_cached`.
After a restart, `open(slug)` can reconnect from that cache; a known numeric id
also works with `open(session_id=123)`.

Account-wide discovery through `ListKernelSessions` needs a web identity where
Kaggle does not accept SDK auth. Its anonymous HTTP 200 empty response is checked
against `GetCurrentUser`, so it cannot silently trigger duplicate compute.
`GetKernel.mostRecentRunId` is only a fallback candidate: a closed latest run
does not prove another interactive session is absent. Discovery/auth/network
failures stop automatic creation. No browser is opened by ordinary API/MCP calls.

Calls wait at most 20 seconds (`wait=2` by default); `run(timeout=300)` controls
the separate execution deadline. Poll the returned job id rather than repeat
the code. A code exception sets `execution_status="error"`; transport job status
can still be `done`. An execution timeout leaves the session `uncertain` because
code may still be running; reconnect or stop explicitly before further work.

Job output defaults to 6,000 characters. Follow `next_offset` using
`job(id, offset=..., max_chars=...)`; this never re-executes code. Text is emitted
once, rich MIME payloads/base64 are omitted, and writes return acknowledgments
without echoing source. Keep useful images/data as remote files and download
them. Completed results are retained for 64 jobs (up to 1,000,000 text chars per
run); older completed results are evicted. Running output becomes available on
completion. Jobs and live Python objects remain in memory, not on disk.

`files` groups list/read/write/upload/download/delete, and `notebook` groups
list/read/append/replace/delete for cells. List defaults to 50 entries; reads
default to 6,000 characters, both use `next_offset`. Text files must be at most
2 MB; download larger/binary files. Paths refer to `/kaggle/working`. `settings`
reads/sets native persistence and optionally accelerator quota. Mutations are
never retried automatically. Keep a single agent instance per trusted caller.

## Low-level Python usage

```python
from kaggle_extend_api import KaggleSessionClient

client = KaggleSessionClient()          # picks up kaggle CLI credentials
session = client.create_session(
    "your-username/your-notebook",      # kernel (notebook) to open a session on
    accelerator="t4",                   # t4 | p100 | tpu | a100 | h100 | l4 | ... or raw shape
    enable_internet=True,
    wait=True,                          # block until the Jupyter server is up
)

print(session.jupyter_url)      # the signed proxy URL (most important artifact)
print(session.tokenized_url)    # ?token= form

tools = session.tools
reply = tools.execute("print('hello from kaggle')")
print(reply["stdout"])

tools.put_file("local.csv", "/kaggle/working/local.csv")
tools.get_file("/kaggle/working/out.parquet", "out.parquet")

client.stop_session(session.session_id)
```

Long-running create (queue + boot can take ~30-120s):

```python
session = client.create_session("user/notebook", wait=False)
# later:
client.wait_session(session, timeout=600)
```

Keepalive (defeats Kaggle's idle shutdown while you work elsewhere):

```python
for beat in session.tools.keepalive(interval=300):
    ...
```

## CLI

```bash
kaggle-ext whoami

# session lifecycle
kaggle-ext session create your-username/your-notebook --accelerator t4 --internet
kaggle-ext session create your-username/your-notebook --no-wait      # prints op name
kaggle-ext session wait --operation operations/create-kernel-session/<id>
kaggle-ext session stop --session-id 355472066
kaggle-ext session status --slug your-username/your-notebook
kaggle-ext session quota
kaggle-ext session logs --slug your-username/your-notebook
kaggle-ext session logs --session-id 355472066

# tools against a live session (pass jupyter_url)
kaggle-ext tool exec --url "$JUPYTER_URL" --code 'print(1+1)'
kaggle-ext tool exec --url "$JUPYTER_URL" < script.py
kaggle-ext tool kernels --url "$JUPYTER_URL"
kaggle-ext tool files list --url "$JUPYTER_URL" --path /kaggle/working
kaggle-ext tool files put  --url "$JUPYTER_URL" --local data.csv --remote /kaggle/working/data.csv
kaggle-ext tool files delete --url "$JUPYTER_URL" --remote /kaggle/working/out.csv
kaggle-ext tool keepalive  --url "$JUPYTER_URL" --interval 300
kaggle-ext tool notebook cells     --url "$JUPYTER_URL" --path my.ipynb
kaggle-ext tool notebook append    --url "$JUPYTER_URL" --path my.ipynb --code 'print("new cell")'
kaggle-ext tool notebook set-cell  --url "$JUPYTER_URL" --path my.ipynb --index 0 --code 'print("edited")'
kaggle-ext tool notebook get       --url "$JUPYTER_URL" --path my.ipynb   # full nbformat JSON
kaggle-ext tool snapshot pull      --url "$JUPYTER_URL" --local ./workdir
kaggle-ext tool snapshot push      --url "$JUPYTER_URL" --local ./workdir

# any kagglesdk method (23 clients / 152 methods)
kaggle-ext raw --list-services
kaggle-ext raw kernels.kernels_api_client.list_kernels --args '{"user":"you"}'
kaggle-ext raw datasets.dataset_api_client.list_datasets --args '{"search":"titanic"}'
kaggle-ext raw competitions.competition_api_client.list_competitions
kaggle-ext raw models.model_api_client.list_models --args '{"search":"llama"}'

# MCP server (stdio) for MCP clients
kaggle-ext mcp
```

## MCP server

Add to any MCP client config:

```json
{
  "mcpServers": {
    "kaggle": { "command": "kaggle-ext", "args": ["mcp"] }
  }
}
```

The MCP server exposes **9 tools**:

| Tool | Use |
| --- | --- |
| `kaggle_status` | Active sessions/login progress; `login=true` starts/reuses OAuth; `discover=true` queries account sessions |
| `kaggle_notebooks` | Find notebook refs; defaults to yours |
| `kaggle_open` | Discover/connect/create and select active session; no Jupyter URL argument |
| `kaggle_run` | Run code once; short reply or job id |
| `kaggle_job` | Wait/read output pages without running code again |
| `kaggle_files` | List/read/write/upload/download/delete |
| `kaggle_notebook` | Read/edit individual cells, no full notebook JSON needed |
| `kaggle_settings` | Native persistence and optional quota |
| `kaggle_stop` | Stop active/named session, including running code |

Typical MCP calls:

```text
kaggle_open({"slug":"user/notebook"})
kaggle_job({"id":"j1","wait":20})         # only if open is still running
kaggle_run({"code":"print(1+1)"})          # active session remembered
kaggle_files({"action":"read","path":"result.txt"})
kaggle_stop({})
```

Sessions have short handles (`s1`, `s2`) when switching between notebooks. Omit
`session` for the active one. Tool instructions describe the common flow and
typed enums limit action choices. Expected errors include `code`, `message`
and `next_action`; input failures use MCP `isError`. Job failures are reported
in `status="error"` rather than losing the job/session reference. Responses use
one compact JSON text block, without duplicated `structuredContent`.

Version 0.2.1 adds automatic OAuth login to this interface. The previous 0.1.0 26-tool MCP is
preserved only in Git commit `21e7aa6`.
The current server has one interface: no legacy tools or profile switch.
Both `kaggle-ext mcp` and `python -m kaggle_extend_api.mcp_server` start the
same 9-tool server. Advanced raw calls, logs and snapshots remain available
through the Python API/CLI when needed.

On Windows, if `kaggle-ext` is not on PATH, use the virtual environment's
Python executable as the MCP command, with args
`["-m", "kaggle_extend_api.cli", "mcp"]`. For this checkout the executable is
`E:\\GHuy\\Job\\kaggle_extend_api\\.venv\\Scripts\\python.exe`.

## Tests

Install test dependencies and run offline API/CLI regressions plus real MCP
stdio initialization, discovery and error handling:

```bash
pip install -e ".[test]"
python -m pytest -q
```

If the Windows temporary directory has restrictive permissions, add
`--basetemp .pytest_cache/test_tmp` to the pytest command.

The live smoke test is opt-in and requires OAuth or API credentials and an
existing notebook intended for testing:

```bash
python scripts/smoke_live.py your-username/test-notebook
python scripts/smoke_agent_live.py your-username/test-notebook
```

Both smokes use CPU sessions and remove their temporary files before stopping
compute. `smoke_live.py` tests the low-level Python API (execution/errors,
binary files, nested restore, notebook CRUD and snapshot).
`smoke_agent_live.py` tests all 9 MCP tools over real stdio, automatic session/
URL discovery in a fresh client, paged output and actionable errors. They work
with MCP SDK 1.x and 2.x. Use a dedicated test notebook with no other active
session. Private notebook settings may report a web-authentication requirement,
which is checked as an expected error.

## Notes

Native persistence usage:

```python
client = KaggleSessionClient()
print(client.get_persistence("user/notebook"))
session = client.create_session("user/notebook", accelerator="cpu",
                                persistence="variables_and_files")
# Uses the existing mode without writing if it already matches.
```

```powershell
kaggle-ext session persistence --slug user/notebook
kaggle-ext session persistence --slug user/notebook --mode variables_and_files
kaggle-ext session create user/notebook --accelerator cpu --persistence variables_and_files
```

In live testing, API OAuth alone read this public notebook's mode and recreated
its saved files and Python variable after cancellation. Changing the mode via
the web RPC returned HTTP 401 with the same OAuth credentials. To change modes,
provide a signed-in `requests.Session` as `web_session=`, or a Netscape/JSON
cookie export as `web_cookies_file=`. CLI/MCP read its location from
`KAGGLE_WEB_COOKIES_FILE`. JSON supports extension exports (a cookie list) and
Playwright exports (`{"cookies": [...]}`). Store the export outside the project.
Authentication happens on Kaggle's site; opening a notebook is not necessary
to export the site's login cookies. With the optional `browser-cookies` or
`web-login` extra installed, the library can read existing Kaggle cookies from
Chrome/Edge/Firefox when SDK authentication is rejected. It filters Kaggle
domains and expired cookies, uses ordinary user access, and never closes an
existing browser. Ordinary persistence calls do not write cookies to disk; the
optional one-time login command below saves its own authenticated state outside
the project. Do not paste cookie contents into chat.

To discover and verify authentication without opening a notebook:

```powershell
pip install "kaggle-extend-api[web-login]"
kaggle-ext auth web-auto --slug user/notebook
```

This command tries saved/SDK authentication and existing browser cookies. Add
`--browser chrome`, `edge` or `firefox` to restrict browser discovery, or
`--no-browser-login` to fail without opening anything. Once verified, extracted
cookies are saved outside the project for later API/CLI/MCP calls.

If discovery fails, `auth web-auto` opens the installed Chrome (or Edge) with a
dedicated persistent auth profile outside the repo. Sign in once; the helper
automatically collects Kaggle cookies, checks a real unchanged-mode write, and
saves a verified session. No extension or manual export is needed. The profile
is separate from your ordinary Chrome profile; it does not open a notebook or
start compute. Firefox uses the normal browser fallback. If OS encryption or a
locked database still prevents reading cookies, export only Kaggle cookies to
`~/.kaggle/kaggle_extend_api_web_cookies.json`. That file is detected and checked
by the same login helper. Signing in cannot remove browser/OS cookie protection.
The Windows Chrome/Edge extractor may therefore require an export even when the
browser is already signed in. The library does not attempt elevation or volume
shadow copies. Browser cookie reading uses
[browser-cookie3's domain-filtered APIs](https://github.com/borisbabic/browser_cookie3).

`auth web-login --slug user/notebook` explicitly opens normal Chrome; select
Edge with `--browser msedge`, or Firefox with `--browser firefox`. A separate
automatically collected persistent login is available with `--managed-profile`;
a temporary Playwright context is available with `--isolated-profile`. They use
[Playwright's authenticated-state APIs](https://playwright.dev/python/docs/auth).
Login cookies are credentials; keep the saved file outside source control.

If you already have an export, no browser needs to open during configuration:

```powershell
kaggle-ext auth web-configure --cookies-file C:\Users\you\.kaggle\web_cookies.json --slug user/notebook
kaggle-ext auth web-status
kaggle-ext session persistence --slug user/notebook --mode files
```

All setup commands verify real write authentication before saving a config
file at `~/.kaggle/kaggle_extend_api_web.json`. That config stores the cookie
file's path only. API/CLI/MCP automatically use it in later calls, without a
notebook browser tab or running session. Explicit client settings and
`KAGGLE_WEB_COOKIES_FILE` take precedence. When the login expires, repeat setup.
An unchanged-mode `set_persistence` shortcut alone does not prove write
authentication; use `check_persistence_auth` or either setup command.

For Python, `KaggleSessionClient(auto_web_auth=True, web_browser="auto")` enables
lazy discovery (the default); `auto_web_auth=False` disables it. An explicit
`web_session`, cookie file or environment override is authoritative: a rejection
is surfaced rather than switching to another account. SDK success and network
errors do not trigger browser discovery. Noninteractive API/MCP calls never
launch a login window; if discovery fails they report the `auth web-auto`
setup command. A browser session is cached in the client only after Kaggle
accepts the request. Ordinary operations retain the public SDK authentication.

Modes are `none`, `files`, `variables`, `variables_and_files`. Changing to `none`
can discard saved native state. Configure the mode before stopping; restoration
is handled by Kaggle, not by this package's file snapshot tools. The web RPC is
not part of the public SDK and may change. A real change with browser cookies
has not yet been tested on the user's account; read, unchanged-mode handling,
and the OAuth-only native runtime roundtrip have been verified.

* One interactive session per kernel: re-creating while one is alive/terminating
  returns `409` — stop the old one first.
* Edits inside the session live in the running container. Persisting a Kaggle
  *version* still goes through the normal push (`SaveKernel`) flow.
* `session status` reflects the kernel's latest batch run (`complete`,
  `running`, ...), not interactive liveness — for that, hit the jupyter URL.
* `logs_stream` streams a kernel's *execution* logs (live SSE while a run is
  active, persisted blob after). Interactive-session output is better read via
  `tools.execute()` on the jupyter channels.
* **Persistence settings** use `GetKernel` / `UpdateKernelPersistence` on the
  Kaggle web RPC. The public `CreateKernelSession` ignores unknown fields.
  Our `persistence=` option reads/sets the notebook setting first and verifies
  changes before creating a session. Omit it to preserve the current setting.
  Settings are distinct from verified runtime save/restore; see TEST_REPORT.md.
  Native saving is controlled by Kaggle and is best effort.
* `delete_file`: Kaggle's container ships a broken send2trash (unwritable trash
  dir → 400). The tool falls back to a kernel-level hard delete automatically.
* Session options (accelerator/language/internet/environment pin) are applied
  at creation per Kaggle semantics — to change, stop and create a new session.
* Verified against the live API (2026-10): create → poll → jupyter 2.12.5
  reachable → execute/upload/download → notebook cell editing → snapshot /
  restore roundtrip → cancel; MCP stdio handshake + tool call; raw dispatcher.

## API surface

* `KaggleSessionClient(api_token=None, username=None, password=None, verbose=False)`
  * `.create_session(slug, *, kernel_type="notebook", language="python", accelerator=None, machine_shape=None, docker_image=None, enable_internet=False, persistence=None, wait=True, timeout=600, poll_interval=3) -> KernelSession`
  * `.get_persistence(slug) -> dict`
  * `.check_persistence_auth(slug) -> dict` (unchanged-mode write check)
  * `.set_persistence(slug, persistence) -> dict` (verified mode, `changed` flag)
  * `.wait_session(session, *, operation_name=None, timeout=600, poll_interval=3) -> KernelSession`
  * `.stop_session(session_id) -> dict`
  * `.session_status(user_name, kernel_slug) -> dict`
  * `.quota() -> dict`
  * `.logs_stream(slug=None, *, session_id=None, version=None, wait_for_logs_url_seconds=60, timeout=320) -> Iterator[dict]`
* `KernelSession`: `.session_id`, `.operation_name`, `.state`, `.jupyter_url`,
  `.tokenized_url`, `.options`, `.tools`, `.wait(client)`, `.stop(client)`, `.to_dict()`, `.from_dict(d)`
* `JupyterTools(base_url)`: `.execute(code, *, timeout=300, kernel_id=None)`,
  `.list_kernels()`, `.start_kernel()`, `.interrupt_kernel(id)`,
  `.restart_kernel(id)`, `.kill_kernel(id)`, `.list_sessions()`,
  `.list_files(path)`, `.get_file(remote, local=None)`, `.put_file(local, remote=None)`,
  `.delete_file(remote)`, `.keepalive(interval=300, max_loops=None)`, `.server_info()`,
  `.get_notebook(path)`, `.save_notebook(nb, path)`, `.list_cells(path)`,
  `.get_cell(path, index)`, `.append_cell(path, code, cell_type="code")`,
  `.set_cell(path, index, code)`, `.delete_cell(path, index)`,
  `.new_code_cell(code)`, `.new_markdown_cell(text)`,
  `.snapshot(local_dir)`, `.restore(local_dir)`
* `KaggleSessionClient.raw(service_path, method, args=None, download_to=None)` —
  call any kagglesdk method; `.raw_services()` enumerates all of them.
* `kaggle_extend_api.mcp_server` — MCP server (`kaggle-ext mcp`), 9 stateful agent tools.
* `parse_channels_url(wss_url) -> (base_url, kernel_id)` — for URLs copied from
  a browser DevTools network tab.
