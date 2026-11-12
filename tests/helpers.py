from types import SimpleNamespace
from unittest.mock import Mock
from kaggle_extend_api import KaggleSessionClient


def fake_client():
    client = KaggleSessionClient.__new__(KaggleSessionClient)
    client.account = "default"
    client.auth = SimpleNamespace(username="owner")
    client.raw = Mock(return_value={"metadata": {"id": 123}})
    return client


def response(data, status=200):
    return SimpleNamespace(status_code=status, json=lambda: data, close=Mock())
