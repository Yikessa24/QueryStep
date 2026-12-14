"""Local Playwright integration. Temporary DB, scripted planner, real API, browser and MCP.

Run from the project root after installing the web dependencies and Playwright.
No learner database, external credentials or developer .env are required.
"""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]


def serve():
    import uvicorn
    from api.main import create_app
    from api.recommend import Recommender
    from tutor.agent import TutorAgent
    from course_content.sql_tasks import SCENARIOS

    class Planner:
        attempts = 0

        async def reply_json(self, *args, **kwargs):
            self.attempts += 1
            plan = ({"actions": [{"name": "check_student_sql", "args": {"scenarios": list(SCENARIOS), "seed": 0}}],
                     "reason": "test_boundary"} if self.attempts == 1 else
                    {"finish": {"kind": "answer", "citations": [{"id": "e1"}], "question": "trace_counterexample",
                                "context_use": "none"}, "reason": "review_evidence"})
            return {"content": json.dumps(plan)}

    with TemporaryDirectory() as tmp:
        app = create_app(database_url=f"sqlite:///{Path(tmp)/'demo.db'}",
                         recommender=Recommender(), tutor=TutorAgent(Planner()))
        uvicorn.run(app, host="127.0.0.1", port=8001, access_log=False)


def run():
    web = ROOT / "web"
    base = "http://127.0.0.1:5174"
    env = {k: v for k, v in os.environ.items() if not k.startswith("QUERYSTEP_")}
    env.update(PYTHONPATH=str(ROOT), QUERYSTEP_WORKBENCH_ISOLATED_DB="1", QUERYSTEP_TEST_WEB_URL=base,
               QUERYSTEP_API_PROXY="http://127.0.0.1:8001", QUERYSTEP_COACH_MODEL="scripted-test-only")
    clients = []
    opener = build_opener(ProxyHandler({}))
    for port in (8001, 5174):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    try:
        clients.append(subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--serve"], env=env, cwd=ROOT))
        clients.append(subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--host", "127.0.0.1",
                                         "--port", "5174", "--strictPort"], env=env, cwd=web))
        deadline = monotonic()+30
        for origin in (env["QUERYSTEP_API_PROXY"], base):
            while True:
                if monotonic() > deadline or any(c.poll() is not None for c in clients):
                    raise RuntimeError("Isolated test server unavailable.")
                try:
                    with opener.open(origin+"/healthz", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    sleep(.2)
        for args in ([], ["--real"]):
            subprocess.run(["node", "tests/browser_workbench.cjs", *args], cwd=ROOT, env=env,
                           check=True, timeout=240)
    finally:
        for child in reversed(clients):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        serve()
    else:
        run()
