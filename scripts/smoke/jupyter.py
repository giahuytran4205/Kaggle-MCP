"""Opt-in live low-level Python API smoke test. Uses CPU and always stops its sessions.

Run: python scripts/smoke/jupyter.py username/notebook-slug
For the agent MCP smoke use scripts/smoke/mcp_stdio.py.
"""

import argparse
import json
import tempfile
import uuid
from pathlib import Path

from kaggle_extend_api import KaggleSessionClient
from kaggle_extend_api.session import KernelSession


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('slug', help='an existing test notebook; sessions use CPU')
    parser.add_argument('--existing-session-json', type=Path)
    args = parser.parse_args()
    api_smoke(args.slug, args.existing_session_json)


if __name__ == '__main__':
    main()
