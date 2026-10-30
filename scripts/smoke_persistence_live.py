"""Opt-in native persistence roundtrip; CPU, unique markers, no snapshots.

Run: python scripts/smoke_persistence_live.py owner/notebook
The notebook must already have Variables and Files enabled, or web cookies
must be configured. Only the sessions created by this script are cancelled.
"""

import argparse
import json
import time
import uuid

from kaggle_extend_api import KaggleSessionClient
from kaggle_extend_api.errors import SessionError


def run(slug):
    client = KaggleSessionClient()
    mode = client.set_persistence(slug, "variables_and_files")
    print("Native mode:", mode["persistence"], "changed:", mode["changed"], flush=True)
    name = "kea_persistence_" + uuid.uuid4().hex
    print("Test marker:", name, flush=True)
    path = "/kaggle/working/" + name + ".txt"
    value = {"marker": name, "answer": 42}
    session = None
    try:
        session = client.create_session(slug, accelerator="cpu", wait=False)
        print("Created first session", session.session_id, flush=True)
        client.wait_session(session, timeout=240)
        result = session.tools.execute(
            f"{name} = {value!r}\nfrom pathlib import Path\nPath({path!r}).write_text({name!r})\nprint('MARKERS_WRITTEN')",
            timeout=60)
        if result["status"] != "ok" or "MARKERS_WRITTEN" not in result["stdout"]:
            raise RuntimeError("Could not create persistence markers")
        client.stop_session(session.session_id)
        print("Stopped first session", session.session_id, flush=True)
        stopped_id = session.session_id
        session = None
        deadline = time.monotonic() + 240
        # GetKernel.currentRunId refers to the notebook version, not the live
        # interactive session. Its value remains set after cancellation.
        # Wait for the cancelled session's persisted logs to become available.
        while True:
            try:
                list(client.logs_stream(session_id=stopped_id, wait_for_logs_url_seconds=0, timeout=30))
                break
            except SessionError as exc:
                if not any(word in str(exc) for word in ("400", "timed out")) or time.monotonic() > deadline:
                    raise
                time.sleep(5)
        while True:
            try:
                session = client.create_session(slug, accelerator="cpu", wait=False)
                break
            except SessionError as exc:
                if "409" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(5)
        print("Created second session", session.session_id, flush=True)
        client.wait_session(session, timeout=240)
        result = session.tools.execute(
            "import json\nfrom pathlib import Path\n"
            f"print(json.dumps({{'file_restored': Path({path!r}).is_file() and Path({path!r}).read_text() == {name!r}, "
            f"'variable_restored': globals().get({name!r}) == {value!r}}}))", timeout=60)
        if result["status"] != "ok":
            raise RuntimeError("Persistence verification execution failed")
        checks = json.loads(result["stdout"].strip())
        print("Native roundtrip:", json.dumps(checks), flush=True)
        return checks
    finally:
        if session is not None:
            try:
                if session.state == "ready":
                    session.tools.execute(
                        f"from pathlib import Path\nPath({path!r}).unlink(missing_ok=True)\nglobals().pop({name!r}, None)\nprint('MARKERS_CLEANED')",
                        timeout=30)
            finally:
                client.stop_session(session.session_id)
                print("Stopped test session", session.session_id, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug")
    checks = run(parser.parse_args().slug)
    if not all(checks.values()):
        raise SystemExit(1)
