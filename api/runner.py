"""Runs the slow agent in the background so the API can answer straight away.

Flow:  the endpoint inserts a drafts row with status 'processing' and returns its id;
       the runner executes the graph; the graph fills the SAME row (needs_human or pending).
Failure: any exception -> the row becomes needs_human with reason agent_error (only the error
       type is stored). A run that is lost (server restart) or never finishes (timeout) is handed
       to a human by sweep_processing(). Nothing is ever left "processing" forever.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from agent.decisions import fail_draft
from agent.graph import Deps, build_graph, run_email, run_risk_alert

log = logging.getLogger("api.runner")


class SyncExecutor:
    """Runs jobs immediately in the calling thread (used by tests)."""

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, wait: bool = True):
        pass


def make_executor(workers: int):
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agent")


class AgentRunner:
    def __init__(self, executor, conn_factory, llm, policy, search, model_dir):
        self.executor, self.conn_factory = executor, conn_factory
        self.llm, self.policy, self.search, self.model_dir = llm, policy, search, model_dir

    def submit_email(self, draft_id: int, email: str) -> None:
        self.executor.submit(self._run, "email", draft_id, email)

    def submit_alert(self, draft_id: int, container_no: str) -> None:
        self.executor.submit(self._run, "risk_alert", draft_id, container_no)

    def _run(self, kind: str, draft_id: int, payload: str) -> None:
        conn = None
        try:
            conn = self.conn_factory()
            deps = Deps(conn, self.llm, self.policy, search=self.search, model_dir=self.model_dir)
            graph = build_graph(deps, pause_for_approval=False)
            if kind == "email":
                run_email(graph, payload, draft_id=draft_id)
            else:
                run_risk_alert(graph, payload, draft_id=draft_id)
            # The graph always stores a result. If it somehow did not, do not leave it hanging.
            fail_draft(conn, draft_id, "agent_error", "the run ended without a result")
        except Exception as exc:  # noqa: BLE001 - a background run must never die silently
            log.error("agent run for draft %s failed: %s", draft_id, type(exc).__name__)
            try:
                conn = conn or self.conn_factory()
                fail_draft(conn, draft_id, "agent_error", type(exc).__name__)
            except Exception as inner:  # noqa: BLE001
                log.error("could not record the failure of draft %s: %s", draft_id,
                          type(inner).__name__)
        finally:
            if conn is not None:
                conn.close()
