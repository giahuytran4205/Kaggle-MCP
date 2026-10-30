from types import SimpleNamespace

import pytest

from kaggle_extend_api import cli


@pytest.mark.parametrize('argv', [
    ['raw'], ['raw', 'invalid'],
    ['tool', 'files', 'put', '--url', 'https://example.com/proxy'],
    ['tool', 'files', 'get', '--url', 'https://example.com/proxy'],
    ['tool', 'notebook', 'set-cell', '--url', 'https://example.com/proxy', '--path', 'test.ipynb'],
])
def test_missing_arguments_are_usage_errors(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert 'Traceback' not in capsys.readouterr().err


def test_json_execution_failure_sets_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(cli, '_tools_from_url', lambda url: SimpleNamespace(execute=lambda *a, **k: {'status': 'error'}))
    with pytest.raises(SystemExit) as exc:
        cli.main(['tool', 'exec', '--url', 'https://example.com/proxy', '--code', 'fail', '--json'])
    assert exc.value.code == 1
    assert 'error' in capsys.readouterr().out


def test_invalid_raw_json_returns_clean_error(monkeypatch, capsys):
    monkeypatch.setattr(cli, 'KaggleSessionClient', lambda **kw: SimpleNamespace())
    assert cli.main(['raw', 'kernels.kernels_api_client.list_kernels', '--args', '{invalid']) == 1
    assert 'Traceback' not in capsys.readouterr().err
