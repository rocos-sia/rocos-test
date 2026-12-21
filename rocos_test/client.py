"""Loopback controller client. Credentials stay in memory."""
from contextlib import contextmanager
import json
import threading
import urllib.request
import uuid


class Controller:
    def __init__(self, config):
        self.control = config["control_port"]
        self.diagnostics = config["diagnostics_port"]
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.headers = {}

    def read(self, port, path, body=None, timeout=3):
        data = None if body is None else json.dumps(body, allow_nan=False).encode()
        headers = {"Content-Type": "application/json", **self.headers} if data else {}
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data, headers)
        with self.http.open(request, timeout=timeout) as response:
            return response.read()

    def call(self, path, body=None, *, port=None):
        target = self.diagnostics if path.startswith("/api/logs") else self.control
        response = json.loads(self.read(port or target, path, body))
        if not response["success"]:
            raise RuntimeError(f"{path}: {response['code']} {response['message']}")
        return response["data"]

    def diagnostics_snapshot(self):
        events = []
        cursor = ""
        while True:
            page = self.call("/api/logs" + ("?after=" + cursor if cursor else ""))
            events.extend(page["events"])
            if page["gap"]:
                # Keep the known events as well as the gap. A prior verified
                # failure takes precedence over missing diagnostic evidence.
                return {"gap": page["gap"], "events": events}
            if not page["has_more"]:
                return events
            if cursor == page["next_id"] or len(events) > 100000:
                raise RuntimeError("Diagnostics pagination did not converge")
            cursor = page["next_id"]

    def state(self):
        return self.call("/api/robot/state")

    @contextmanager
    def control_lease(self):
        owner = self.call("/api/control/acquire", {
            "client_id": str(uuid.uuid4()), "client_name": "rocos-test",
        })
        self.headers = {"X-Rocos-Client-Id": owner["client_id"],
                        "X-Rocos-Control-Token": owner["token"]}
        done = threading.Event()
        errors = []

        def renew():
            while not done.wait(owner["heartbeat_interval_seconds"]):
                try:
                    self.call("/api/control/heartbeat", {})
                except Exception as error:
                    errors.append(error)
                    return

        worker = threading.Thread(target=renew)
        worker.start()
        try:
            status = self.call("/api/control/status")
            if not status["has_owner"] or status["owner_client_id"] != owner["client_id"]:
                raise RuntimeError("Control lease owner mismatch")
            yield
            if errors:
                raise errors[0]
        finally:
            done.set()
            worker.join()
            try:
                self.call("/api/control/release", {})
            finally:
                self.headers = {}
