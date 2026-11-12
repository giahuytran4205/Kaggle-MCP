# API / MCP verification — updated 2026-11-12

## Named accounts, live jobs and OAuth renewal — v0.3.0

Removed native persistence controls, their MCP/settings/creation arguments,
the CLI `session persistence` / `auth web-*` commands, all browser-cookie
readers and the Playwright/browser-cookie optional dependencies. SDK-only
read-only session discovery remains, with anonymous empty-response rejection.
It never launches browser login/cookie extraction to change notebook settings.
The only browser flow left is explicit/initial-missing-credential OAuth.

The MCP now exposes **10 tools**: accounts, status, notebooks, quota, open, run,
job, files, notebook and stop. Accounts supports login/status/list/use/logout.
Named account credentials are separate; default shares the official CLI file.
Aliases are bound to a verified username and cannot silently change identity.
Session/job selectors route to their embedded account; contradictory selectors
are rejected. Active-default switching does not retarget existing handles.
Local logout cancels pending login and disables future operations for that
account without stopping compute or revoking other grants. Captured local job
logs remain readable. Every tool has an explicit account selector, and session
operations also support session/job selectors where applicable.

Session IDs now include account and notebook/custom name; job IDs include the
session, task name, UTC timestamp and random suffix. Unique names may be used
as selectors within an account; ambiguous names require qualified handles.
Default job names derive from Python syntax rather than argument literals.
Account-scoped session-id caching is atomic and locked across processes.

Jupyter execution reports matching events to an optional callback while code
runs. Job logs consume stdout/stderr, plain display text and errors directly
from IOPub; unrelated request output and rich base64 are excluded. `job logs`
supports bounded long polling/cursors, `trace` includes timestamps and kernel/
request ids with event text offsets, `list` filters jobs by account/session,
and `interrupt` targets the selected execution's kernel. Reads can run alongside
code; file/notebook mutations require idle. Memory retention is documented:
64 jobs/account, latest 1M text characters/job and 256 events/job. History is not
durable across MCP restart and no log file is downloaded/synchronized.

Replaced dependence on SDK refresh persistence with a source-aware credential
manager. It reloads saved state after obtaining a cross-process lock, refreshes
five minutes before expiry through the documented OAuth refresh grant,
preserves refresh-token rotation, and saves atomically to the correct account
file. One forced refresh/retry is allowed after an explicit SDK HTTP 401;
timeouts/403s are not mutation retries. Temporary refresh failure retains the
grant and does not open a new browser. Missing/revoked refresh grants are a
distinct LoginRequired condition. Default CLI-compatible OAuth remains usable.

Validation on 2026-11-12:

- **141 tests passed** on Python 3.14.3 / MCP 2.3.0 / kagglesdk 0.1.37 and
  **141 passed** on Python 3.13.11 / MCP 1.26.0 / kagglesdk 0.1.30. Obsolete
  cookie/persistence tests were removed; account/live-log regressions added.
- Real local callback/stdio tests exercise named OAuth login, retry after
  consent, logout, account switching, target isolation, live output before
  completion, trace, interrupt, pagination/retention, and absence of old tools.
  Synthetic account files cover expiry, token rotation, concurrent refresh,
  source-file isolation, revoked grants, network outages and no blind retries.
- On the user's actual default OAuth login, an explicit refresh grant succeeded,
  updated stored credentials and authenticated a quota API read. No browser
  login, API key or replacement authorization grant was required.
- Live real-stdio smoke exercised all 10 tools on private test notebook
  `giahuytran1/kea-live-jobs-aef82cfb`, CPU session **368794111**. A fresh client
  resolved that session/URL, and STEP_1 was readable with status=running and
  kernel/request trace before STEP_2. Then file/notebook CRUD, paged output and
  an expected Python error passed. Temporary files were removed, compute was
  stopped and the scratch notebook deleted. Earlier trial session **368793607**
  was also stopped and its scratch notebook removed. Initial scratch-ref setup
  failures were corrected/cleaned before the successful smoke.
- Reinstalled v0.3.0 into the existing Codex MCP command. A fresh process started
  outside the repo discovered 10 tools, confirmed persistence tools absent,
  and successfully called accounts/status, quota, notebooks and job listing.
  Source/script compilation passed. No real second account was available;
  multi-account login/logout/refresh correctness is tested with isolated profiles.

Earlier sections below describe historical versions and removed capabilities.

## Automatic OAuth login — version 0.2.1, 2026-10-30

Added `kaggle-ext auth login` and exported `login()` for browser OAuth using
the SDK's authorization URL builder/client id, CLI-equivalent default scope,
PKCE/state, and shared `~/.kaggle/credentials.json` format. It prefers normal
Chrome, receives a loopback callback automatically, verifies tokens through
introspection and atomically saves only verified credentials. Existing login
is reused; manual keys and token copying are unnecessary. A fixed callback
deadline closes the listener. Invalid state/favicon requests do not abort
login, and callback codes/tokens are not logged or emitted in tool results.

MCP starts a single background OAuth flow when initial credential resolution
fails, returns `authentication_pending`, and exposes progress through the
existing `kaggle_status` tool. `kaggle_status(login=true)` explicitly starts or
reuses login. The tool count remains 9; no browser is opened on an editor web
authentication failure after SDK initialization. Set `KAGGLE_EXT_AUTO_LOGIN=0`
to disable implicit browser opening. OAuth does not supply editor web cookies;
`auth web-auto` remains the separate path for persistence writes/account lists.

Fixed preemptive OAuth renewal: the tested SDK versions' expiry check permits
stale tokens until 30 minutes after expiry. The wrapper now refreshes five
minutes before expiry, including before updating an existing SDK HTTP session.

**167 tests passed on both MCP 2.3.0 / kagglesdk 0.1.37 and MCP 1.26.0 /
kagglesdk 0.1.30.** New coverage includes real loopback callbacks, PKCE exchange,
CLI-format loading, invalid state, denial, callback timeout/listener cleanup,
verification failure preserving existing credentials, reuse and browser
fallback, preemptive refresh, and a real stdio subprocess resuming notebook
calls after a synthetic OAuth callback. Token exchange/consent are synthetic
in those tests; no replacement grant was created on the user's live account.

The installed Codex command was exercised from outside the repository with
version 0.2.1: `kaggle_status(login=true)` returned authenticated OAuth reuse,
all 9 tools were discovered, and `kaggle_notebooks` succeeded using the user's
existing OAuth login. No API key was requested, no redundant browser was opened,
and no compute was allocated. Editable package reinstall and compilation passed.

## Agent API and compact MCP — 2026-10-30

The `kaggle-ext mcp` server now exposes 9 stateful tools. Per the user's request,
the original 26-tool implementation is preserved only in baseline commit
`21e7aa6`, and has been removed from the current source. There is no profile
switch; both CLI and module entry points serve the same new tools. Added the exported `KaggleAgent` Python API: active session handles,
background open/run jobs, bounded waits, paged text, grouped files/notebook edits,
native persistence/quota settings, and explicit stop. No signed URL is required
or emitted by agent tools. Results are one compact JSON text block; application
errors are JSON with code/message/next_action and MCP isError=true. Code errors
are separate from transport-job completion. Tool annotations identify reads and
potentially destructive operations.

Discovery now includes the editor's `ListKernelSessions` RPC and public
GetOperation URL resolution. A real unauthenticated list probe returned 200 with
only quota defaults, identical to the OAuth-only empty response. Empty lists
are now checked against `GetCurrentUser` before being trusted; failures trigger
the existing browser/saved-cookie fallback. Full account discovery and private
notebook web settings still need accepted web authentication. SDK-created
session ids are atomically cached outside the repo, without URLs or tokens, so
fresh processes can reconnect by slug without web authentication. Latest-run
metadata is only a candidate, never proof that other compute is absent. Auto
mode fails safely on inconclusive discovery; explicit create is available.

Concurrency/error regressions cover duplicate opens, refusing a second run on
a busy session, polling without re-execution, stopping during readiness waits,
code timeouts leaving uncertain state, ambiguous create failures, known 409
conflicts, auth recovery, output pagination/MIME omission, output eviction,
anonymous discovery, secret URL redaction, external id caching, text size checks,
and paged cell/file operations. Real stdio tests exercise discovery/validation,
the fake-backed complete agent flow, error recovery and absence of legacy tools.
Low-level SSE regressions remain in the Python API tests.

Final offline regression: **148 tests passed on both** Python 3.14.3 /
kagglesdk 0.1.37 / MCP 2.3.0 and Python 3.13.11 / kagglesdk 0.1.30 / MCP 1.26.0.
Sources and scripts compile. The editable package was rebuilt/reinstalled.
Exact credential matching across 32 source/test/script/doc files found zero
matches for current OAuth access/refresh credentials.

Live `scripts/smoke_agent_live.py` exercised all 9 tools over real stdio on a
temporary **private** notebook, `giahuytran1/kea-agent-smoke-87b808c9`:

- CPU session **363879520** opened and ran code successfully.
- A fresh API client independently found that session by slug and resolved its
  Jupyter URL from the saved id/operation. Its Jupyter server probe succeeded.
- Verified direct text read/write, file upload/download/delete, notebook cell
  append/list/replace/read/delete, 7,001 characters of output read in pages
  without re-execution, and an expected ValueError with a usable follow-up call.
- Native settings on the private notebook correctly reported web authentication
  required. A live persistence mode change remains unverified; this smoke did
  not change persistence or use GPU allocation.
- Removed temporary remote files, stopped session 363879520, and deleted the
  private scratch notebook. Initial CPU API probes 363868746 and 363869133 were
  also cancelled. The chosen original notebook returned a creation conflict
  during agent smoke; no new session was created by that rejected request.

Measured MCP tool-discovery JSON: **7,098 characters / 9 tools**, compared with
**15,636 characters / 26 tools** for the old implementation before its removal, about **55% fewer schema
characters**. This is a character measurement, not a tokenizer benchmark.
The live agent smoke passed with MCP 2.3.0; MCP 1.26.0 was exercised over real
stdio with a fake Kaggle backend in the offline suite.

Run the new MCP smoke only against a dedicated test notebook:

```powershell
.venv\Scripts\python.exe scripts/smoke_agent_live.py owner/test-notebook
```

Baseline commit `21e7aa6` was also checked from an isolated archive: 124 tests
passed with MCP 2.3.0. The rest of this file preserves earlier verification
history; old tool names below refer to that baseline, not current tools.

Test notebook: `giahuytran1/notebookc655d6e79f`. Live sessions used CPU.

## Recheck requested by user — 2026-10-05

- The complete live MCP smoke script passed in a single run: all 24 tools,
  including `kaggle_session_wait` retaining the correct id and persisted logs
  becoming readable after termination. Test session `355509938` was cancelled
  and its temporary files were removed.
- 72 tests passed on both environments listed below (MCP 1.26.0 and 2.3.0).
  This supersedes the original 61-test result.
- Deeper error checks reproduced and fixed OAuth-file crashes for JSON arrays,
  strings, numbers and null, plus failure to close/wrap a timeout while reading
  an HTTP log-error body.
- A real local HTTP SSE server reproduced two additional bugs: small events
  stayed buffered until timeout, and multiline events were split into separate
  log entries. The parser now reads events promptly and combines their data
  lines, including LF, CRLF and CR line endings and UTF-8 text. Event framing
  follows the [SSE specification](https://html.spec.whatwg.org/multipage/server-sent-events.html#event-stream-interpretation).
- Actual MCP stdio subprocesses were tested against the local HTTP server for
  successful live SSE reads and HTTP 400 errors, with a successful subsequent
  tool-discovery request in both cases.
- Kaggle still returned 400 briefly during cancellation; bounded retries then
  successfully read its empty persisted log. Nonempty SSE from Kaggle itself
  remains unverified; nonempty SSE transport was verified on the local server.

## Results

- 61 offline tests passed with Python 3.14.3, kagglesdk 0.1.37, MCP 2.3.0.
- The same 61 tests passed with Python 3.13.11, kagglesdk 0.1.30, MCP 1.26.0.
- Both environments exercised an actual stdio server subprocess: initialization,
  all 24 tool schemas, argument validation, error details and follow-up calls.
- Live Python API passed create/poll, server info, successful execution, Python
  exception output, binary upload/download, nested directory restore, notebook
  cell CRUD, snapshot and cancellation.
- All 24 MCP tools were successfully called over stdio against Kaggle, across
  the live runs. The final session's 23 other tools passed in one run; its log
  tool passed in a separate call after termination completed.
- The editable package was rebuilt/reinstalled in `.venv`; Python sources and
  the live test script passed compilation.
- Temporary remote files were removed and every session created by these
  checks was cancelled. No notebook version was saved.

## Fixes

- MCP SDK 1.x/2.x import compatibility and actionable tool errors.
- Explicit basic authentication precedence, classic-file username resolution,
  retained bearer token for bare-slug normalization, malformed credentials
  fallback, and OAuth refresh propagation to an existing SDK HTTP session.
- Session id recovery when completed operations omit their creation metadata;
  CLI/MCP wait now return the id. MCP create also supports `wait=false`.
- Raw SDK calls use the method's declared request class and deserialize nested
  request objects; malformed inputs and API failures return package errors.
  Streamed downloads are closed after use.
- File URL encoding, creation of nested restore directories, rejection of a
  missing restore directory, and consistent network errors.
- Kernel execution ignores unrelated idle/output events, requires both the
  shell reply and IOPub idle, and reports aborted/incomplete execution as errors.
- CLI validates required operation arguments and returns a failure exit code
  for failed execution even with `--json`.
- Logs support session ids through the SDK RPC binding, handle empty persisted
  responses, close streams at MCP limits, and expose configurable read timeouts.

## Limits observed

Kaggle returned 404 for the notebook's older batch log. Interactive session logs
returned 400 while the session was active/terminating; after termination the
same session returned 200 with an empty log. Notebook code output was verified
through Jupyter execution. Nonempty live SSE log delivery was tested offline
with mocked events, not verified against Kaggle in this run.

GPU/TPU allocation and every individual raw SDK endpoint were not exercised.

## Native persistence — 2026-10-06

Final regression suite: **97 passed** with Python 3.14.3 / MCP 2.3.0 and
**97 passed** with Python 3.13.11 / MCP 1.26.0. These include the existing
API/MCP error regressions plus native persistence coverage.

Implemented `get_persistence`, `set_persistence`, the optional `persistence=`
creation argument, `session persistence` CLI, and MCP tools
`kaggle_persistence_get` / `kaggle_persistence_set` (26 tools in total).
Modes: none, files, variables, variables_and_files. The setter verifies the
mode by reading it back; it does not send an ignored field to the public
CreateKernelSession request. Already matching modes return `changed: false`
without writing. An authentication failure stops creation before allocating
a session.

The public Kaggle editor JavaScript confirmed the wire request:
`UpdateKernelPersistence({kernelId, persistence})`. GetKernel on the web RPC
returned `PERSISTENCE_MODE_FILES_AND_VARS` for notebook id 127841394. With the
existing API OAuth, an UpdateKernelPersistence request using the unchanged
mode returned HTTP 401. Mode changes need a signed-in web session. The package
accepts an external Netscape/JSON export or a supplied requests.Session; it
does not extract browser credentials or persist cookies.

Live native runtime roundtrip on `giahuytran1/notebookc655d6e79f`, using API
OAuth only and CPU:

- Created session **355523033**, wrote a uniquely named Python dictionary
  and file under `/kaggle/working`, then cancelled the session.
- Waited for termination, then created session **355523306**.
- Without re-running the assignment or using snapshot/restore, verification
  returned `{"file_restored": true, "variable_restored": true}`. The file's
  contents and dictionary value matched the originals.
- Removed the test markers and cancelled session 355523306. Earlier trial
  sessions 355520817, 355522078 and recovery session 355522511 were also
  cancelled; recovery cleaned the markers left by trial wait failures.
- MCP stdio discovered 26 tools; native getter and unchanged-mode setter both
  passed live, returning `variables_and_files` and `changed: false`.

The first trial incorrectly waited on GetKernel.currentRunId, which refers
to the notebook version and remains set after cancellation. The final smoke
script waits on availability of the cancelled session's persisted logs,
with bounded retries for termination errors/timeouts and creation conflicts.

A live change to a different mode with real web cookies has **not** been
verified: no cookie file was supplied. The changed-mode wire request,
readback verification, 401/403 handling, cookie parsing/filtering, and failure
before session creation are covered by automated tests. GPU variable state,
installed packages and all variable types were not tested.

## Authentication without a notebook browser tab — 2026-10-06

Added `auth web-login` (optional Playwright dependency), `auth web-configure`,
`auth web-status`, saved cookie-file location discovery for API/CLI/MCP, and
`check_persistence_auth`. The login helper opens only Kaggle's login page in a
fresh context, never a notebook or compute session. An unchanged-mode write
checks actual authorization before credentials/configuration are saved. Future
persistence calls use requests.Session with the saved cookies and open no
browser. Files default to the user's `.kaggle` directory outside this repo;
the config contains a path only.

Additional live OAuth-only probes, using an unchanged-mode write:

- Kaggle homepage GET returned 200 and supplied a CSRF cookie.
- The web UpdateKernelPersistence RPC still returned 401 when supplied both
  OAuth and that CSRF value.
- The corresponding `/api/v1` and `api.kaggle.com/v1` routes returned 404.
- Notebook mode remained `variables_and_files`. No compute session was started.

**105 tests passed on both MCP 1.x and 2.x**. The new tests cover credential path discovery,
environment precedence, configuration without cookie contents, real write
probing instead of an unchanged-mode shortcut, no config saved on auth failure,
login-page-only navigation, login browser cleanup, and saving credentials only
after verification. Browser/login behavior is mocked in these tests; a human
Kaggle login and a live switch to another mode remain unverified until web
authentication is supplied. Playwright 1.63.0 was installed in `.venv` for the
optional interactive helper. It was not launched during this verification.

## Reproduce

### Existing-browser discovery and normal Chrome fallback — 2026-10-06

Added lazy automatic browser-cookie discovery after an SDK-auth rejection,
`auto_web_auth` / `web_browser` client options, and `auth web-auto`. Supported
readers are Chrome, Edge and Firefox through optional browser-cookie3. Windows
Chrome/Edge profile databases are tried individually. Only unexpired Kaggle
cookies are returned; errors expose classifications without credential values.
Privileged volume shadow-copy fallback is disabled. A session is cached only
after the Kaggle RPC accepts it, and explicit authentication is not replaced
with a different browser identity.

Normal browser login is now the default fallback: the existing Chrome/Edge/
Firefox is opened with its ordinary profile and no debugging arguments.
Login detection is automatic. The previous fresh Playwright context requires
explicit `--isolated-profile`. If ordinary cookie reads remain blocked, the
helper can detect a Kaggle-only cookie export at the displayed external path
and verify it before saving configuration. Neither path opens a notebook or
allocates compute. Noninteractive API/MCP calls do not open browser windows.

Live `auth web-auto --no-browser-login` on this machine failed safely: SDK web
write authentication was rejected, and four Chrome profile candidates, one Edge
candidate, and the Firefox reader were unavailable or could not decrypt/read
cookies. No cookies or authentication configuration were saved by that run.
After the user's request to use their current Chrome, Kaggle's login URL was
opened there and redirected to the homepage, which visibly showed the already
signed-in account Gia Huy Trần. This confirms browser login, not cookie
extraction or API write permission. The dedicated temporary-profile auth
process and its own browser children were stopped; the user's Chrome was kept.

**120 tests passed on both MCP 1.x and 2.x.** Added coverage includes SDK success
without browser reads, SDK rejection with browser fallback, closing rejected
sessions, caching accepted sessions, preserving explicit identity, avoiding
discovery on network errors, expiry/domain filtering, secret-free error output,
multi-profile discovery, disabled shadow copies, verified-only credential
saving, optional normal login, cookie-export detection, and launch arguments
without temporary profiles/debugging flags. A live change to a different
persistence mode remains unverified until a readable web session is supplied.

```powershell
.venv\Scripts\python.exe -m pytest -q --basetemp .pytest_cache/test_tmp
.venv\Scripts\python.exe scripts/smoke_live.py giahuytran1/notebookc655d6e79f
.venv\Scripts\python.exe scripts/smoke_persistence_live.py giahuytran1/notebookc655d6e79f
```

The second command creates CPU sessions and performs live file/notebook edits
in its own temporary directories. It requires Kaggle credentials and MCP 2.x.
The third creates two CPU sessions, checks native file and variable restoration,
and cleans its own markers. It requires Variables and Files already enabled,
or web authentication to enable it first.
