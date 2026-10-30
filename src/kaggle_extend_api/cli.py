"""``kaggle-ext`` command line interface."""

import argparse
import json
import sys

from kaggle_extend_api import (
    KaggleSessionClient,
    JupyterTools,
    parse_channels_url,
)
from kaggle_extend_api.accelerators import MACHINE_SHAPES
from kaggle_extend_api.errors import KaggleExtendError
from kaggle_extend_api.persistence import PERSISTENCE_MODES


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _tools_from_url(url: str) -> JupyterTools:
    if "/api/kernels/" in url and url.startswith("wss"):
        base, _ = parse_channels_url(url)
        return JupyterTools(base)
    if url.rstrip("/").endswith("/proxy"):
        return JupyterTools(url)
    raise SystemExit(
        "--url must be the session jupyter_url (https://.../proxy) or a "
        "wss://.../proxy/api/kernels/<id>/channels URL"
    )


# ---------------------------------------------------------------- sessions


def cmd_session_create(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    session = client.create_session(
        args.slug,
        kernel_type=args.type,
        language=args.language,
        accelerator=args.accelerator,
        docker_image=args.docker_image,
        enable_internet=args.internet,
        persistence=args.persistence,
        wait=not args.no_wait,
        timeout=args.timeout,
    )
    if args.json:
        _print_json(session.to_dict())
        return
    print(f"session_id: {session.session_id}")
    print(f"state:      {session.state}")
    if session.jupyter_url:
        print(f"jupyter_url: {session.jupyter_url}")
    if session.tokenized_url:
        print(f"tokenized_url: {session.tokenized_url}")
    if not session.jupyter_url:
        print(f"(poll later: kaggle-ext session wait --operation {session.operation_name})")


def cmd_session_wait(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    # wait_session needs a KernelSession; build a transient one for output.
    from kaggle_extend_api.session import KernelSession

    transient = KernelSession(session_id=0, operation_name=args.operation, slug="")
    client.wait_session(transient, operation_name=args.operation, timeout=args.timeout)
    if args.json:
        _print_json({"operation": args.operation, **transient.to_dict()})
        return
    print(f"state: {transient.state}")
    print(f"jupyter_url: {transient.jupyter_url}")
    print(f"tokenized_url: {transient.tokenized_url}")


def cmd_session_stop(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    result = client.stop_session(args.session_id)
    if args.json:
        _print_json(result)
    else:
        print(f"stopped session {result['session_id']}")


def cmd_session_status(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    user, slug = client._normalize_slug(args.slug).split("/", 1)
    result = client.session_status(user, slug)
    if args.json:
        _print_json({"slug": args.slug, **result})
    else:
        print(f"{args.slug}: {result['status']}" + (
            f" ({result['failure_message']})" if result["failure_message"] else ""))


def cmd_session_quota(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    _print_json(client.quota())


def cmd_session_persistence(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    result = (client.get_persistence(args.slug) if args.mode is None
              else client.set_persistence(args.slug, args.mode))
    _print_json(result)


def cmd_session_logs(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    for event in client.logs_stream(args.slug, session_id=args.session_id, version=args.version):
        line = event.get("data", "")
        if line:
            print(line)


# -------------------------------------------------------------------- tools


def cmd_tool_exec(args) -> None:
    tools = _tools_from_url(args.url)
    code = args.code if args.code is not None else sys.stdin.read()
    reply = tools.execute(code, timeout=args.timeout)
    if args.json:
        _print_json(reply)
        if reply["status"] == "error":
            sys.exit(1)
        return
    if reply["stdout"]:
        print(reply["stdout"], end="")
    if reply["stderr"]:
        print(reply["stderr"], end="", file=sys.stderr)
    for out in reply["outputs"]:
        if out.get("output_type") in ("execute_result", "display_data"):
            data = out.get("data") or {}
            text = data.get("text/plain") or next(iter(data.values()), "")
            print(text if isinstance(text, str) else text)
    if reply["status"] == "error":
        err = reply["error"] or {}
        print(f"{err.get('ename')}: {err.get('evalue')}", file=sys.stderr)
        for line in err.get("traceback") or []:
            print(line, file=sys.stderr)
        sys.exit(1)


def cmd_tool_kernels(args) -> None:
    tools = _tools_from_url(args.url)
    kernels = tools.list_kernels()
    if args.json:
        _print_json(kernels)
        return
    for k in kernels:
        print(k["id"], k.get("name"), k.get("execution_state"))


def cmd_tool_files(args) -> None:
    tools = _tools_from_url(args.url)
    if args.files_cmd == "list":
        listing = tools.list_files(args.path)
        if args.json:
            _print_json(listing)
            return
        for entry in listing.get("content", []):
            print(f"{entry.get('type'):6} {(entry.get('size') or 0):>10}  {entry.get('name')}")
    elif args.files_cmd == "get":
        saved = tools.get_file(args.remote, args.local)
        print(saved)
    elif args.files_cmd == "put":
        saved = tools.put_file(args.local, args.remote)
        print(saved)
    elif args.files_cmd == "delete":
        tools.delete_file(args.remote)
        print(f"deleted {args.remote}")


def cmd_tool_keepalive(args) -> None:
    tools = _tools_from_url(args.url)
    for beat in tools.keepalive(interval=args.interval, max_loops=args.loops):
        print(f"keepalive #{beat['runs']} at {beat['at']}", flush=True)


def cmd_tool_notebook(args) -> None:
    tools = _tools_from_url(args.url)
    if args.notebook_cmd == "cells":
        for cell in tools.list_cells(args.path):
            print(f"[{cell['index']:>3}] {cell['type']:8} {cell['first_line']}")
    elif args.notebook_cmd == "get-cell":
        print(_cell_source_of(tools, args), end="")
    elif args.notebook_cmd == "append":
        code = args.code if args.code is not None else sys.stdin.read()
        tools.append_cell(args.path, code, cell_type=args.cell_type)
        print(f"appended {args.cell_type} cell to {args.path}")
    elif args.notebook_cmd == "set-cell":
        code = args.code if args.code is not None else sys.stdin.read()
        tools.set_cell(args.path, args.index, code)
        print(f"set cell {args.index} of {args.path}")
    elif args.notebook_cmd == "delete-cell":
        tools.delete_cell(args.path, args.index)
        print(f"deleted cell {args.index} of {args.path}")
    elif args.notebook_cmd == "get":
        _print_json(tools.get_notebook(args.path))
    elif args.notebook_cmd == "save":
        notebook = json.load(sys.stdin)
        tools.save_notebook(notebook, args.path)
        print(f"saved {args.path}")


def _cell_source_of(tools, args) -> str:
    return tools.get_cell(args.path, args.index)


def cmd_tool_snapshot(args) -> None:
    tools = _tools_from_url(args.url)
    if args.snapshot_cmd == "pull":
        files = tools.snapshot(args.local)
    else:
        files = tools.restore(args.local)
    print(f"{len(files)} files:")
    for rel in files:
        print(" ", rel)


def cmd_raw(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    if args.list_services:
        _print_json(client.raw_services())
        return
    method_args = json.loads(args.args) if args.args else {}
    result = client.raw(args.service_method.rpartition(".")[0],
                        args.service_method.rpartition(".")[2],
                        method_args, download_to=args.download)
    _print_json(result)


def cmd_mcp(_args) -> None:
    from kaggle_extend_api.mcp_server import serve
    serve()


def cmd_auth_whoami(args) -> None:
    client = KaggleSessionClient(verbose=args.verbose)
    info = {"mode": client.auth.mode, "username": client.auth.username}
    _print_json(info)


def cmd_auth_login(args) -> None:
    from kaggle_extend_api.oauth import login
    _print_json(login(force=args.force, no_launch_browser=args.no_launch_browser, timeout=args.timeout))


def cmd_auth_web_configure(args) -> None:
    from pathlib import Path
    from kaggle_extend_api.web_auth import save_cookie_location

    location = str(Path(args.cookies_file).expanduser().resolve(strict=True))
    client = KaggleSessionClient(web_cookies_file=location)
    result = client.check_persistence_auth(args.slug)
    # Save only after the real write-authentication check succeeds.
    result["config_file"] = save_cookie_location(location)
    _print_json(result)


def cmd_auth_web_status(_args) -> None:
    from kaggle_extend_api.web_auth import web_auth_status
    _print_json(web_auth_status())


def cmd_auth_web_login(args) -> None:
    from kaggle_extend_api.web_login import login_web
    _print_json(login_web(args.slug, channel=args.browser, isolated=args.isolated_profile,
                         managed=args.managed_profile, timeout=args.timeout))


def cmd_auth_web_auto(args) -> None:
    from kaggle_extend_api.web_auth import auto_web_auth
    _print_json(auto_web_auth(args.slug, browser=args.browser, interactive=not args.no_browser_login))


# -------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kaggle-ext",
        description="Extended Kaggle API: interactive sessions with a live Jupyter server URL.",
    )
    verbose_parent = argparse.ArgumentParser(add_help=False)
    verbose_parent.add_argument("--verbose", action="store_true", help="show raw API traffic")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, help=None):
        p = sub.add_parser(name, help=help, parents=[verbose_parent])
        return p

    p = add("whoami", "show resolved auth mode/username")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_auth_whoami)

    p = add("auth", "sign in through Kaggle OAuth or configure editor web authentication")
    a = p.add_subparsers(dest="auth_cmd", required=True)
    p = a.add_parser("login", help="Kaggle CLI-compatible browser OAuth; no manual key")
    p.add_argument("--force", action="store_true", help="sign in again instead of reusing existing credentials")
    p.add_argument("--no-launch-browser", action="store_true", help="print login link and receive the local browser callback")
    p.add_argument("--timeout", type=float, default=300)
    p.set_defaults(func=cmd_auth_login)
    p = a.add_parser("web-configure", help="verify a cookie export and remember its path outside the project")
    p.add_argument("--cookies-file", required=True)
    p.add_argument("--slug", required=True, help="notebook used for an unchanged-mode write-auth check")
    p.set_defaults(func=cmd_auth_web_configure)
    p = a.add_parser("web-status", help="show saved web-auth location without secrets")
    p.set_defaults(func=cmd_auth_web_status)
    p = a.add_parser("web-login", help="one-time Kaggle login; never opens a notebook")
    p.add_argument("--slug", required=True, help="notebook id resolved by HTTP for unchanged-mode auth check")
    p.add_argument("--browser", choices=["chrome", "msedge", "firefox"], default="chrome")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--isolated-profile", action="store_true", help="use a temporary Playwright login context")
    modes.add_argument("--managed-profile", action="store_true", help="automatically collect cookies using a dedicated persistent Chrome/Edge profile; no export or extension")
    p.add_argument("--timeout", type=float, default=600, help="seconds to wait for login (default: 600)")
    p.set_defaults(func=cmd_auth_web_login)
    p = a.add_parser("web-auto", help="try SDK and existing browser login, then sign in once if needed")
    p.add_argument("--slug", required=True)
    p.add_argument("--browser", choices=["auto", "chrome", "edge", "firefox"], default="auto")
    p.add_argument("--no-browser-login", action="store_true", help="fail instead of opening a login window")
    p.set_defaults(func=cmd_auth_web_auto)

    p = add("session", help="interactive session lifecycle")
    s = p.add_subparsers(dest="session_cmd", required=True)

    p = s.add_parser("create", parents=[verbose_parent], help="create an interactive (editable) session")
    p.add_argument("slug", help="username/kernel-slug")
    p.add_argument("--type", default="notebook", choices=["notebook", "script"])
    p.add_argument("--language", default="python", choices=["python", "r"])
    p.add_argument(
        "--accelerator", default=None,
        help=f"alias or machine shape: t4, p100, tpu, a100, h100, l4... (raw: {', '.join(sorted(MACHINE_SHAPES))})",
    )
    p.add_argument("--docker-image", default=None, help="pin a kaggle docker image")
    p.add_argument("--internet", action="store_true", help="enable internet in session")
    p.add_argument("--no-wait", action="store_true", help="do not wait for the server")
    p.add_argument("--timeout", type=float, default=600.0)
    p.add_argument("--json", action="store_true")
    p.add_argument("--persistence", choices=list(PERSISTENCE_MODES),
                   help="native persistence mode; omitted preserves notebook setting")
    p.set_defaults(func=cmd_session_create)

    p = s.add_parser("wait", parents=[verbose_parent], help="poll a create operation for its jupyter url")
    p.add_argument("--operation", required=True, help="operations/create-kernel-session/<id>")
    p.add_argument("--timeout", type=float, default=600.0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_session_wait)

    p = s.add_parser("stop", parents=[verbose_parent], help="stop (cancel) a session")
    p.add_argument("--session-id", type=int, required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_session_stop)

    p = s.add_parser("status", parents=[verbose_parent], help="kernel run status (latest version)")
    p.add_argument("--slug", required=True, help="username/kernel-slug")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_session_status)

    p = s.add_parser("persistence", parents=[verbose_parent], help="read/set native notebook persistence")
    p.add_argument("--slug", required=True)
    p.add_argument("--mode", choices=list(PERSISTENCE_MODES), help="omit to read; changing needs web cookies")
    p.set_defaults(func=cmd_session_persistence)

    p = s.add_parser("quota", parents=[verbose_parent], help="GPU/TPU weekly quota")
    p.set_defaults(func=cmd_session_quota)

    p = s.add_parser("logs", help="stream session logs (SSE)", parents=[verbose_parent])
    log_target = p.add_mutually_exclusive_group(required=True)
    log_target.add_argument("--slug", help="username/kernel-slug (latest batch run)")
    log_target.add_argument("--session-id", type=int, help="interactive session id")
    p.add_argument("--version", type=int, default=None, help="specific kernel version")
    p.set_defaults(func=cmd_session_logs)

    p = add("tool", help="use a live session's jupyter server")
    t = p.add_subparsers(dest="tool_cmd", required=True)

    p = t.add_parser("exec", parents=[verbose_parent], help="execute code in the session")
    p.add_argument("--url", required=True, help="session jupyter_url")
    p.add_argument("--code", default=None, help="code to run (default: stdin)")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tool_exec)

    p = t.add_parser("kernels", parents=[verbose_parent], help="list kernels in the session")
    p.add_argument("--url", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tool_kernels)

    p = t.add_parser("files", parents=[verbose_parent], help="file operations inside the session")
    p.add_argument("--url", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--path", default="/kaggle/working", help="list: directory path")
    p.add_argument("--local", default=None, help="put/get: local path")
    p.add_argument("--remote", default=None, help="get/put/delete: session path")
    p.add_argument("files_cmd", choices=["list", "get", "put", "delete"])
    p.set_defaults(func=cmd_tool_files)

    p = t.add_parser("keepalive", parents=[verbose_parent], help="keep the session from idle-shutting down")
    p.add_argument("--url", required=True)
    p.add_argument("--interval", type=float, default=300.0)
    p.add_argument("--loops", type=int, default=None, help="stop after N beats (default: forever)")
    p.set_defaults(func=cmd_tool_keepalive)

    p = t.add_parser("notebook", parents=[verbose_parent], help="edit a .ipynb inside the session")
    p.add_argument("--url", required=True)
    p.add_argument("--path", required=True, help="notebook path in working dir, e.g. my.ipynb")
    p.add_argument("--index", type=int, default=None, help="cell index (get/set/delete-cell)")
    p.add_argument("--code", default=None, help="cell source (append/set-cell; default stdin)")
    p.add_argument("--cell-type", default="code", choices=["code", "markdown"])
    p.add_argument("notebook_cmd", choices=["cells", "get-cell", "append", "set-cell", "delete-cell", "get", "save"])
    p.set_defaults(func=cmd_tool_notebook)

    p = t.add_parser("snapshot", parents=[verbose_parent], help="pull/restore the whole working dir")
    p.add_argument("--url", required=True)
    p.add_argument("--local", required=True, help="local directory")
    p.add_argument("snapshot_cmd", choices=["pull", "push"])
    p.set_defaults(func=cmd_tool_snapshot)

    p = add("raw", "call any kagglesdk service method")
    p.add_argument("service_method", nargs="?", help="service.path.method, e.g. kernels.kernels_api_client.list_kernels")
    p.add_argument("--args", default=None, help="JSON object of request fields")
    p.add_argument("--download", default=None, help="save streamed response to this file")
    p.add_argument("--list-services", action="store_true", help="list every service/method")
    p.set_defaults(func=cmd_raw)

    p = add("mcp", "run the MCP server over stdio")
    p.set_defaults(func=cmd_mcp)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "raw" and not args.list_services:
        if not args.service_method or not all(args.service_method.rpartition(".")[::2]):
            parser.error("raw requires service.path.method or --list-services")
    if args.command == "tool" and args.tool_cmd == "files":
        if args.files_cmd == "put" and not args.local:
            parser.error("files put requires --local")
        if args.files_cmd in ("get", "delete") and not args.remote:
            parser.error(f"files {args.files_cmd} requires --remote")
    if args.command == "tool" and args.tool_cmd == "notebook":
        if args.notebook_cmd in ("get-cell", "set-cell", "delete-cell") and args.index is None:
            parser.error(f"notebook {args.notebook_cmd} requires --index")
    try:
        args.func(args)
        return 0
    except KaggleExtendError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
