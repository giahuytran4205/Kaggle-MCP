# Dashboard and shell

After [installation](install.md), run these commands from the MCP Python
environment.

```sh
kaggle-dashboard --port 8791
# Reopen the same dashboard from another terminal.
kaggle-dashboard --port 8791 --open
# List running dashboards and stop one or all of them.
kaggle-dashboard list
kaggle-dashboard stop 8791
kaggle-dashboard stop --all
# Replace an existing dashboard on the same port.
kaggle-dashboard --port 8791 --replace
```

Use `python -m kaggle_extend_api.dashboard` if the command is outside your
PATH, or add `--no-browser` to start without opening a tab. Keep the private
launch URL local. Anyone with the key and access
to the listener can run commands on connected Kaggle sessions. Do not expose
the listener over a tunnel.

## Settings

English is the default. Choose **Settings → Language → Tiếng Việt** to
switch immediately. Your browser remembers the choice for this origin.

Use **Dark mode** to switch themes and **Reduce motion** to minimize
transitions. The dashboard also respects the device's reduced motion setting.

## Manage accounts

Open **Manage accounts** in the sidebar to add a local name, follow the Kaggle
OAuth link, and approve access in a separate tab. Return to the dashboard
to check the result. The callback listens on loopback only. Cancelling a
pending login preserves existing credentials.

The account card opens a menu for switching profiles or editing the current
profile. Use **Edit account** to sign in again or change the dashboard display
name. The star in **Manage accounts** sets the default for MCP calls that omit
an account. Signing out removes the local login shared
with MCP after confirmation. The name `default` shares credentials with
the Kaggle CLI. Sign-out neither revokes remote grants nor stops compute.

The sidebar shows GPU time remaining for the selected account. The ring
indicates remaining time after both
usage and reservations. Select it to see the breakdown, reset time and
manual refresh button. The view updates every five minutes. Reset time is displayed as reported by Kaggle.

## Navigation

- Use `Ctrl+B` or `Cmd+B` to collapse the sidebar to icons. Search, Connect,
  activity, GPU quota, Manage accounts and Settings remain available. Shortcuts leave terminal
  input alone.
- Drag the desktop sidebar edge to change its width. The resize control also
  supports arrow keys and a double-click to reset the width.
- Hover or focus a session, then use the pin to keep it at the top of
  its account. Pins are stored in this browser for each account.

- Press `Ctrl+K` or `Cmd+K` outside Bash to search accounts, notebook names
  and IDs. Use the arrow keys and Enter to open a session.
- The activity and cell tabs retain independent search terms and filters
  until you switch sessions. Escape closes the detail panel.
- Kernel status refreshes about every 30 seconds. Scroll
  up to pause log following. Use the jump-to-bottom button to resume. Clearing
  the view does not remove the journal or modify the notebook.
- On desktop, open both Output and Bash to enable the split view.
  Drag the top edge to resize the console. Drag the divider between panes
  to change their widths. Both dividers support arrow keys and a double-click
  to restore their default position. When the window narrows, use the
  Output and Bash controls to switch between panes.
  Minimizing the console keeps both connections open.
  Closing the tab, reloading or switching sessions disconnects it.
- The browser remembers the access key, session selection, layout and theme
  in local storage for this origin. Use a trusted browser profile.

## Notebook output

**Cell** groups each recorded execution with its source and ordered output.
The view supports streams, tracebacks, static HTML tables and formatting,
Markdown, JSON, PNG, JPEG and SVG. Active scripts, external embeds and
JavaScript widgets are unsupported. HTML and Markdown are sanitized locally.

Start an updated MCP process for new rich previews. Older history retains
only what the original process recorded. Each preview stores up to 64
outputs and 524,288 output characters. Source and individual text fields
are capped at 32,768 characters. The newest output takes priority when a
cell exceeds the limit. Image contents cannot be automatically redacted.

## Monitoring

- Recent sessions come from the local ID cache and may have expired. Enter
  an existing ID to connect directly. Viewing kernels never allocates a session.
- Following a kernel reads new IOPub events only. It cannot recover earlier
  output. Switch tabs to keep following, or stop watching to disconnect.
- Updated MCP processes share an activity journal while the dashboard is
  running. Existing processes can finish normally. Start a new MCP process
  to discover the shell tool and record calls. No restart of Kaggle compute
  is required.
- The journal keeps up to 500 local records in the accounts directory under
  `dashboard/events.db`. Entries include arguments, result previews and job
  snapshots. Large fields and logs are truncated. Recording is best effort
  and may drop events under load. Terminal keystrokes are excluded. Common
  credential fields and URLs are masked, but arbitrary code and output can
  contain sensitive data. Set `KAGGLE_EXT_AUDIT=0` on an MCP process to opt
  out. To clear history, close the dashboard, wait 20 seconds and remove
  the journal and its SQLite sidecar files.

## Shell isolation

Each Bash command or interactive terminal uses a dedicated temporary Python
kernel in the selected Kaggle session. This consumes additional RAM and
shares the filesystem, GPU and process environment with other workloads.
The shell starts in `/kaggle/working`. It cannot inspect Python variables in
the training kernel. Use the interactive terminal for persistent shell
state. The interactive prompt shows the working directory. Input and output
travel independently over a Jupyter Comm in the auxiliary kernel. Printable
ASCII at a fresh Bash prompt appears locally while the remote PTY confirms it.
Program input and control keys use normal PTY echo and remain subject to
network latency.
The MCP command returns combined output up to 64 KiB and accepts a
timeout of 1–300 seconds.

Close the terminal before shutting down the dashboard. A disconnected tab
expires after 25 seconds without polls. Network loss or a forced shutdown
can leave an auxiliary kernel behind. Check the kernel list before retrying.
The web client bundles xterm.js 5.5.0 and addon-fit 0.10.0 with MIT licenses.

## Interface assets

The overview lists up to eight recent events in the selected session. Select a row
to inspect its arguments and result in the side panel. Minimize the output panel to return to
the overview while continuing to follow the kernel.

The React frontend uses Mantine for controls, navigation, dialogs, tables
and transitions. Motion handles layout changes without remounting the shell.
The console uses react-resizable-panels and xterm.js. All assets are local.

## Development

Run `pnpm install --frozen-lockfile` and `pnpm run build` in `ui/`.
The build writes the browser bundle and dependency notices to
`src/kaggle_extend_api/web/`. Node is only needed during development.

- `src/theme.js` defines Mantine defaults, colors and typography.
- `src/main.jsx` handles access, account selection and confirmation dialogs.
- `src/workspace.jsx` manages session tabs and console visibility.
- `src/navigation.jsx`, `src/kernel.jsx` and `src/activity.jsx` render the
  account tree, kernel status and activity history.
- `src/accounts.jsx` manages account actions. `src/settings.jsx` manages
  language, color scheme and reduced motion.
- `src/motion.js` defines shared transition timings for Motion, Mantine and CSS.
  `src/i18n.js` and `src/vi.json` configure translations.
- `src/notebook.jsx` renders cell previews. `src/quota.jsx` displays GPU usage.
- `src/console.jsx` keeps Output and Bash mounted when the layout changes.
  `src/client.js` owns polling and channel cleanup, and
  `src/terminal-echo.js` displays pending keystrokes at a Bash prompt.

See [browser tests](testing.md#dashboard) before updating the checked-in bundle.
