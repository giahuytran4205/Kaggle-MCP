"""Opt-in live API + MCP smoke test. Uses CPU and always stops its sessions.

Run: python scripts/smoke_live.py username/notebook-slug
Requires MCP SDK 2.x; ordinary offline tests support both SDK 1.x and 2.x.
"""

import argparse
import asyncio
import json
import sys
import tempfile
import uuid
from pathlib import Path

from kaggle_extend_api import KaggleSessionClient
from kaggle_extend_api.session import KernelSession
from mcp import Client
from mcp.client.stdio import StdioServerParameters


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def notebook():
    return {'nbformat': 4, 'nbformat_minor': 4, 'metadata': {}, 'cells': []}


def api_smoke(slug, existing):
    client = KaggleSessionClient()
    session = KernelSession.from_dict(json.loads(existing.read_text())) if existing else client.create_session(slug, wait=False)
    prefix = 'kea_smoke_' + uuid.uuid4().hex[:10]
    try:
        client.wait_session(session, timeout=180)
        tools = session.tools
        reply = tools.execute("print('API_OK', 1+1)", timeout=30)
        check(reply['status'] == 'ok' and reply['stdout'] == 'API_OK 2\n', 'API execution failed')
        check(tools.execute('raise ValueError("expected smoke error")', timeout=30)['status'] == 'error', 'Python errors lost')
        with tempfile.TemporaryDirectory(prefix='kea_live_') as local:
            root = Path(local)
            payload = root / prefix / 'nested' / 'file #%.bin'
            payload.parent.mkdir(parents=True)
            payload.write_bytes(bytes(range(256)))
            check(tools.restore(str(root)) == [prefix + '/nested/file #%.bin'], 'restore failed')
            tools.get_file(prefix + '/nested/file #%.bin', str(root / 'download.bin'))
            check((root / 'download.bin').read_bytes() == payload.read_bytes(), 'file bytes changed')
            path = prefix + '/test.ipynb'
            tools.save_notebook(notebook(), path)
            tools.append_cell(path, 'print(1)')
            tools.append_cell(path, '# test', cell_type='markdown')
            tools.set_cell(path, 0, 'print(2)')
            check(tools.get_cell(path, 0) == 'print(2)', 'cell editing failed')
            tools.delete_cell(path, 1)
            check(len(tools.list_cells(path)) == 1, 'cell deletion failed')
            saved = tools.snapshot(str(root / 'snapshot'))
            check(prefix + '/nested/file #%.bin' in saved, 'snapshot missed nested file')
            check((root / 'snapshot' / prefix / 'nested' / 'file #%.bin').read_bytes() == payload.read_bytes(), 'snapshot bytes changed')
            tools.delete_file(prefix + '/nested/file #%.bin')
        print('PASS live Python API: execution, errors, binary files, nested restore, notebook CRUD, snapshot', flush=True)
    finally:
        try:
            if session.state == 'ready':
                session.tools.execute(f'import shutil; shutil.rmtree({json.dumps("/kaggle/working/" + prefix)}, ignore_errors=True)', timeout=30)
        finally:
            client.stop_session(session.session_id)
            print('Stopped API session', session.session_id, flush=True)


async def mcp_smoke(slug):
    params = StdioServerParameters(command=sys.executable, args=['-m', 'kaggle_extend_api.cli', 'mcp'])
    called = set()
    prefix = 'kea_mcp_' + uuid.uuid4().hex[:10]
    session_id = None
    url = None
    async with Client(params, read_timeout_seconds=240) as client:
        async def call(name, **args):
            result = await client.call_tool(name, args)
            check(not result.is_error, f'{name}: {result.content}')
            called.add(name)
            print('PASS', name, flush=True)
            if result.structured_content is not None:
                value = result.structured_content
                return value['result'] if set(value) == {'result'} else value
            texts = [c.text for c in result.content if hasattr(c, 'text')]
            return json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]

        discovered = {t.name for t in (await client.list_tools()).tools}
        try:
            await call('kaggle_whoami')
            await call('kaggle_quota')
            await call('kaggle_raw_services')
            owner = slug.split('/')[0]
            await call('kaggle_raw', service_method='kernels.kernels_api_client.list_kernels', args_json=json.dumps({'user': owner, 'page_size': 1}))
            await call('kaggle_session_status', slug=slug)
            persistence = await call('kaggle_persistence_get', slug=slug)
            unchanged = await call('kaggle_persistence_set', slug=slug, persistence=persistence['persistence'])
            check(not unchanged['changed'], 'idempotent persistence changed notebook')
            created = await call('kaggle_session_create', slug=slug, accelerator='cpu', wait=False)
            session_id = created['session_id']
            print('MCP session', session_id, flush=True)
            ready = await call('kaggle_session_wait', operation=created['operation_name'], timeout=180)
            check(ready['session_id'] == session_id, 'MCP wait lost session id')
            url = ready['jupyter_url']
            result = await call('kaggle_exec', url=url, code="print('MCP_OK', 2+2)", timeout=30)
            check(result['stdout'] == 'MCP_OK 4\n' and result['status'] == 'ok', 'MCP exec failed')
            await call('kaggle_kernels_list', url=url)
            await call('kaggle_files_list', url=url)
            with tempfile.TemporaryDirectory(prefix='kea_mcp_') as local:
                root = Path(local)
                payload = root / prefix / 'subdir' / 'payload #%.txt'
                payload.parent.mkdir(parents=True)
                payload.write_text('MCP unicode: tiếng Việt', encoding='utf-8')
                await call('kaggle_restore', url=url, local_dir=str(root))
                remote = prefix + '/subdir/payload #%.txt'
                await call('kaggle_file_put', url=url, local=str(payload), remote=remote)
                await call('kaggle_file_get', url=url, remote=remote, local=str(root / 'out.txt'))
                check((root / 'out.txt').read_bytes() == payload.read_bytes(), 'MCP file bytes changed')
                path = prefix + '/test.ipynb'
                await call('kaggle_notebook_save', url=url, path=path, notebook=notebook())
                await call('kaggle_notebook_append', url=url, path=path, code='print(1)')
                await call('kaggle_notebook_append', url=url, path=path, code='# markdown', cell_type='markdown')
                await call('kaggle_notebook_set_cell', url=url, path=path, index=0, code='print(2)')
                cell = await call('kaggle_notebook_get_cell', url=url, path=path, index=0)
                check(cell['source'] == 'print(2)', 'MCP notebook editing failed')
                await call('kaggle_notebook_cells', url=url, path=path)
                await call('kaggle_notebook_get', url=url, path=path)
                await call('kaggle_notebook_delete_cell', url=url, path=path, index=1)
                await call('kaggle_snapshot', url=url, local_dir=str(root / 'snapshot'))
                check((root / 'snapshot' / remote).read_bytes() == payload.read_bytes(), 'MCP snapshot bytes changed')
                await call('kaggle_file_delete', url=url, remote=remote)
        finally:
            if session_id:
                try:
                    if url:
                        await call('kaggle_exec', url=url, code=f'import shutil; shutil.rmtree({json.dumps("/kaggle/working/" + prefix)}, ignore_errors=True)', timeout=30)
                finally:
                    # Also clean up if the MCP connection has failed.
                    try:
                        await call('kaggle_session_stop', session_id=session_id)
                    except Exception:
                        KaggleSessionClient().stop_session(session_id)
                    print('Stopped MCP session', session_id, flush=True)
                    # Interactive code output is on Jupyter channels. Persisted
                    # execution logs may be empty; read after stop to avoid
                    # waiting on an idle SSE connection.
                    for attempt in range(8):
                        result = await client.call_tool('kaggle_logs', {
                            'session_id': session_id, 'limit': 1, 'timeout': 10,
                            'wait_for_logs_url_seconds': 1,
                        })
                        if not result.is_error:
                            called.add('kaggle_logs')
                            print('PASS kaggle_logs (persisted logs after termination)', flush=True)
                            break
                        detail = ' '.join(c.text for c in result.content if hasattr(c, 'text'))
                        # Cancel returns before the worker finishes terminating.
                        # Kaggle returns 400/404 until its persisted log is ready.
                        if attempt == 7 or not any(s in detail for s in ('failed: 400', 'failed: 404')):
                            check(False, 'kaggle_logs: ' + detail)
                        await asyncio.sleep(min(2 ** attempt, 10))
        check(called == discovered, f'Untested MCP tools: {discovered - called}')
        print(f'PASS all {len(called)} MCP tools over stdio', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('slug', help='an existing test notebook; sessions use CPU')
    parser.add_argument('--existing-session-json', type=Path)
    parser.add_argument('--only-mcp', action='store_true', help='run only the MCP portion')
    args = parser.parse_args()
    if not args.only_mcp:
        api_smoke(args.slug, args.existing_session_json)
    asyncio.run(mcp_smoke(args.slug))


if __name__ == '__main__':
    main()
