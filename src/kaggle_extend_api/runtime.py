"""Per-account agent/login routing for one trusted MCP process."""
import threading
from kaggle_extend_api import accounts
from kaggle_extend_api.agent import KaggleAgent
from kaggle_extend_api.auth import resolve_auth
from kaggle_extend_api.errors import LoginRequired
from kaggle_extend_api.oauth import OAuthLogin


class AccountRuntime:
    def __init__(self):
        self.agents = {}
        self.logins = {}
        self.lock = threading.RLock()

    def target(self, account=None, session=None, job=None):
        selector = session or job or ""
        embedded = selector.split("/", 1)[0] if "/" in selector else None
        name = accounts.account_name(account or embedded or accounts.selected())
        if embedded and embedded != name:
            raise ValueError("Selected account does not own this session/job handle")
        return name

    def agent(self, account=None, session=None, job=None, *, local=False):
        name = self.target(account, session, job)
        if not local:
            accounts.ensure_enabled(name)
        with self.lock:
            if name not in self.agents:
                self.agents[name] = KaggleAgent(account=name)
            return self.agents[name]

    def login(self, account=None, force=False, launch_browser=True):
        name = self.target(account)
        with self.lock:
            agent = self.agents.get(name)
            if force and agent and any(not task.done.is_set() for task in agent._jobs.values()):
                raise ValueError("Cannot replace credentials while this account has running jobs; wait or interrupt/stop them first")
        if not force:
            try:
                context, _ = resolve_auth(account=name)
                with self.lock:
                    flow = self.logins.get(name)
                    if flow and flow.status()["status"] != "pending":
                        self.logins.pop(name, None)
                return {"status": "authenticated", "account": name, "username": context.username, "reused": True}
            except LoginRequired:
                pass
        with self.lock:
            flow = self.logins.get(name)
            if flow is None or flow.status()["status"] != "pending":
                flow = OAuthLogin(account=name)
                self.logins[name] = flow
            return flow.start(launch_browser=launch_browser)

    def status(self, account=None, session=None, job=None, discover=False):
        name = self.target(account, session, job)
        with self.lock:
            agent = self.agents.get(name)
            if agent is None:
                agent = self.agents.setdefault(name, KaggleAgent(account=name))
            result = agent.status(discover=False, session=session, job=job)
            flow = self.logins.get(name)
            if flow:
                result["login"] = flow.status()
        if discover:
            result.update(self.agent(name).status(discover=True, session=session, job=job))
        return result

    def logout(self, account=None):
        name = self.target(account)
        with self.lock:
            flow = self.logins.get(name)
            if flow and flow.status()["status"] == "pending":
                flow.cancel()
            self.logins.pop(name, None)
            result = accounts.logout(name)
            agent = self.agents.get(name)
            if agent:
                agent._client_value = None
            return result
