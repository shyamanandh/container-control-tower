"""The LangGraph agent: email (or risk alert) -> checked draft -> human approval -> logged decision.

  extract -> scan -> classify -> gather -> draft -> self_check -> route
      route -> human_queue (needs_human, END)
      route -> store_pending -> approval (interrupt: waits for a person) -> log_decision -> END

State passed between nodes (all JSON-friendly): trigger, email_text, as_of, containers, rejected,
flags, intent, intent_confidence, results (tool results per container), facts, kb_chunks, draft,
draft_confidence, check, halt (reason a human is needed), draft_id, decision, path.

ANY problem on the way (LLM down, bad check digit, injection, charge error, failed self-check,
low confidence) sets `halt`: later steps are skipped and the case lands in the human queue with
whatever deterministic results were already found. Nothing here raises for a normal problem.
"""

from __future__ import annotations

import operator
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, TypedDict

import psycopg
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent import prompts, tools
from agent.checks import (
    ONGOING_SENTENCE,
    RISK_DISCLAIMER,
    has_ongoing_charge,
    self_check,
    wrap_alert,
)
from agent.decisions import (
    DecisionError,
    create_draft,
    finish_draft,
    get_draft,
    log_decision,
)
from agent.extract import extract_containers
from agent.facts import build_facts
from agent.llm import LLM, LLMUnavailable, complete_json
from agent.rag import search_rules
from agent.safety import scan_email

RISK_PHRASES = ("lower than usual", "about usual", "higher than usual")
NO_EMAIL = "(no customer email: this is an automatic alert about a container)"


class State(TypedDict, total=False):
    trigger: str  # email | risk_alert
    email_text: str
    as_of: str | None
    containers: list[str]
    rejected: list[dict]
    flags: list[str]
    intent: str | None
    intent_confidence: float | None
    results: dict
    facts: dict
    kb_chunks: list[dict]
    kb_error: str | None
    draft: str | None
    draft_kind: str | None  # llm | template
    draft_confidence: float | None
    check: dict | None
    halt: str | None
    halt_detail: str | None
    route: str | None
    draft_id: int | None
    decision: dict | None
    path: Annotated[list[str], operator.add]


@dataclass
class Deps:
    conn: psycopg.Connection
    llm: LLM
    policy: dict
    search: Any = search_rules  # (query, k) -> {"ok", "chunks"}; tests pass a fake
    model_dir: Any = None
    nodes: dict | None = field(default=None, repr=False)  # filled by node_functions()


def _halt(state: State, reason: str, detail: str | None = None) -> dict:
    return {} if state.get("halt") else {"halt": reason, "halt_detail": detail}


def make_nodes(deps: Deps) -> dict:
    """The node functions. ONE set is shared by the CLI graph and the API graph."""
    policy = deps.policy["agent"]
    min_conf = float(policy["min_confidence"])

    def as_of_of(state: State) -> datetime:
        return datetime.fromisoformat(state["as_of"])

    # ---------------------------------------------------------------- nodes
    def extract(state: State) -> dict:
        out: dict = {"path": ["extract"], "flags": [], "results": {}, "rejected": []}
        as_of = state.get("as_of")
        if not as_of:  # default = the data snapshot time, NEVER the wall clock
            snap = tools.snapshot_time(deps.conn)
            if snap is None:
                return {**out, "halt": "no_data_loaded", "halt_detail": "no EDI files loaded yet"}
            as_of = snap.isoformat()
        out["as_of"] = as_of
        if state["trigger"] == "risk_alert":
            out["containers"] = list(state.get("containers", []))
            return out
        found = extract_containers(state.get("email_text", ""))
        out["containers"], out["rejected"] = found.valid, found.rejected
        if len(found.valid) > int(policy["max_containers_per_email"]):
            out.update(halt="too_many_containers", halt_detail=f"{len(found.valid)} containers")
        elif not found.valid and not found.rejected:
            out.update(halt="no_container_found", halt_detail="no container number in the email")
        return out

    def scan(state: State) -> dict:
        out: dict = {"path": ["scan"]}
        if state["trigger"] == "email":
            flags = scan_email(state.get("email_text", ""))
            out["flags"] = flags
            if flags:
                out.update(_halt(state, "injection_suspected", ", ".join(flags)))
        return out

    def classify(state: State) -> dict:
        out: dict = {"path": ["classify"]}
        if state.get("halt") or state["trigger"] == "risk_alert":
            if state["trigger"] == "risk_alert":
                out["intent"] = "risk_alert"
            return out
        if not state["containers"]:
            return out  # only invalid numbers: handled by the template reply
        try:
            answer = complete_json(deps.llm, prompts.CLASSIFY_SYSTEM,
                                   prompts.classify_user(state["email_text"]))
        except LLMUnavailable as exc:
            return _halt(state, "llm_unavailable", str(exc)) | out
        intent = answer.get("intent")
        try:
            conf = float(answer.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        if intent not in prompts.INTENTS:
            intent, conf = "other", 0.0
        out.update(intent=intent, intent_confidence=conf)
        if intent == "other":
            out.update(_halt(state, "other_intent"))
        elif conf < min_conf:
            out.update(_halt(state, "low_confidence", f"intent confidence {conf:.2f}"))
        return out

    def gather(state: State) -> dict:
        """Deterministic tools. They run even when a human is needed, so the row keeps the facts."""
        out: dict = {"path": ["gather"]}
        if not state["containers"]:
            return out
        as_of, intent = as_of_of(state), state.get("intent")
        results: dict = {}
        # Tools per question: where_is = timeline; free_time = + free time; charges = + charges.
        # With no usable intent (a human is needed anyway) run everything for the reviewer.
        want_charges = intent in (None, "other", "charges")
        want_free = intent in (None, "other", "free_time", "risk_alert", "charges")
        want_risk = intent != "where_is"
        for no in state["containers"]:
            r = {"timeline": tools.get_timeline_tool(deps.conn, no, as_of)}
            if want_charges:
                r["charges"] = tools.calc_charges_tool(deps.conn, no, as_of, deps.policy)
            if want_free:
                r["free_time"] = tools.free_time_tool(deps.conn, no, as_of, deps.policy)
            if want_risk:
                kwargs = {"model_dir": deps.model_dir} if deps.model_dir else {}
                r["risk"] = tools.get_risk_tool(deps.conn, no, deps.policy, **kwargs)
            results[no] = r
        out["results"] = results
        for tool, reason in (("charges", "charge_error"), ("free_time", "free_time_needs_human")):
            broken = [no for no, r in results.items() if (r.get(tool) or {}).get("needs_human")]
            # for a charges question the free-time fields are only an extra: a failure there
            # alone never sends the email to a human (the charge itself decides that)
            wanted = {"charges": want_charges,
                      "free_time": want_free and intent != "charges"}[tool]
            if broken and wanted:
                out.update(_halt(state, reason,
                                 "; ".join(results[no][tool]["error"] for no in broken)))
        return out

    def draft(state: State) -> dict:
        out: dict = {"path": ["draft"]}
        if state.get("halt"):
            return out
        if not state["containers"]:  # only numbers with a wrong check digit
            written = ", ".join(f'"{r["text"]}"' for r in state["rejected"])
            out.update(draft_kind="template", draft_confidence=1.0, draft=(
                f"Thank you for your message. We could not match {written} to a valid container "
                "number: the check digit does not match, so it may contain a typo. Please send "
                "the number again so we can look it up. A member of staff will review this reply."
            ))
            return out
        intent = state.get("intent")
        facts = build_facts(intent, state["containers"], state["results"], as_of_of(state))
        out["facts"] = facts
        found = deps.search(f"{intent}: {state.get('email_text', '')[:300]}",
                            int(policy["kb_top_k"]))
        chunks = found.get("chunks", [])
        out.update(kb_chunks=chunks, kb_error=None if found.get("ok", True) else found["error"])
        email = state.get("email_text") or NO_EMAIL
        try:
            answer = complete_json(deps.llm, prompts.draft_system(intent),
                                   prompts.draft_user(email, intent or "other", facts, chunks))
        except LLMUnavailable as exc:
            return _halt(state, "llm_unavailable", str(exc)) | out
        reply = answer.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            return _halt(state, "llm_unavailable", "the model returned no reply") | out
        try:
            conf = float(answer.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        known = {c["source"] for c in chunks}
        cited = [s for s in answer.get("sources", []) if isinstance(s, str) and s in known]
        out.update(draft_kind="llm", draft=reply.strip(),
                   draft_confidence=min(conf, state.get("intent_confidence") or 1.0),
                   kb_chunks=[{**c, "cited": c["source"] in cited} for c in chunks])
        return out

    def check(state: State) -> dict:
        out: dict = {"path": ["self_check"]}
        if state.get("halt") or state.get("draft_kind") != "llm":
            return out
        report = self_check(state["draft"], state["facts"], state["containers"],
                            state.get("intent"))
        out["check"] = {"ok": report.ok, "problems": report.problems}
        if not report.ok:
            out.update(_halt(state, "check_failed", "; ".join(report.problems)))
            return out
        text = state["draft"]
        if (has_ongoing_charge(state["facts"])
                and ONGOING_SENTENCE.lower() not in " ".join(text.lower().split())):
            text += f"\n\n{ONGOING_SENTENCE}"  # fixed sentence, added by code (never the model)
        final = self_check(text, state["facts"], state["containers"], state.get("intent"),
                           final=True)  # the finished text must carry the sentence
        if not final.ok:
            out["check"] = {"ok": False, "problems": final.problems}
            out.update(_halt(state, "check_failed", "; ".join(final.problems)))
            return out
        if state.get("trigger") == "risk_alert":
            text = wrap_alert(text)  # fixed greeting and sign-off, added by code
        if any(p in text.lower() for p in RISK_PHRASES):  # fixed sentence, added by code
            text += f"\n\n{RISK_DISCLAIMER}"
        cited = [c["source"] for c in state.get("kb_chunks", []) if c.get("cited")]
        if cited:
            text += "\n\nSource: " + ", ".join(dict.fromkeys(cited))
        out["draft"] = text
        return out

    def route(state: State) -> dict:
        out: dict = {"path": ["route"]}
        if not state.get("halt") and (state.get("draft_confidence") or 0) < min_conf:
            out.update(halt="low_confidence",
                       halt_detail=f"draft confidence {state.get('draft_confidence')}")
        halted = state.get("halt") or out.get("halt")
        out["route"] = "human" if halted else "pending"
        return out

    def row_state(state: State) -> dict:
        """Everything a reviewer needs, stored in the row (incl. score + SHAP reasons)."""
        risks = {no: r.get("risk") for no, r in state.get("results", {}).items()}
        return {
            "as_of": state.get("as_of"), "results": state.get("results"),
            "facts": state.get("facts"),
            "kb_chunks": state.get("kb_chunks"), "kb_error": state.get("kb_error"),
            "check": state.get("check"), "flags": state.get("flags"),
            "rejected": state.get("rejected"), "intent_confidence": state.get("intent_confidence"),
            "risk_for_reviewer": risks, "halt": state.get("halt"),
            "halt_detail": state.get("halt_detail"), "path": state.get("path"),
        }

    def store(status: str):
        def node(state: State) -> dict:
            fields = dict(
                intent=state.get("intent"), containers=state.get("containers", []),
                text=state.get("draft") or "", confidence=state.get("draft_confidence"),
                status=status, route_reason=state.get("halt") if status == "needs_human" else None,
                state=row_state(state),
                as_of=datetime.fromisoformat(state["as_of"]) if state.get("as_of") else None,
            )
            draft_id = state.get("draft_id")
            if draft_id:  # the API created a processing row before the run: fill it in
                if not finish_draft(deps.conn, draft_id, **fields):
                    return {"path": [f"store_{status}"],
                            "halt_detail": "result discarded: the row was no longer processing"}
            else:
                draft_id = create_draft(deps.conn, trigger=state["trigger"],
                                        email_text=state.get("email_text"), **fields)
            return {"path": [f"store_{status}"], "draft_id": draft_id}
        return node

    def approval(state: State) -> dict:
        decision = interrupt({"draft_id": state["draft_id"], "waiting_for": "approve/edit/reject"})
        return {"path": ["approval"], "decision": decision}

    def decide(state: State) -> dict:
        d = state["decision"] or {}
        try:
            log_decision(deps.conn, state["draft_id"], d.get("decision", ""),
                         d.get("reviewer_note"), d.get("edited_text"))
        except DecisionError as exc:  # e.g. already decided through the API: the row wins
            return {"path": ["log_decision"], "halt_detail": f"not applied: {exc}"}
        return {"path": ["log_decision"]}

    return {
        "extract": extract, "scan": scan, "classify": classify, "gather": gather, "draft": draft,
        "self_check": check, "route": route, "human_queue": store("needs_human"),
        "store_pending": store("pending"), "approval": approval, "log_decision": decide,
    }


def node_functions(deps: Deps) -> dict:
    """make_nodes(), built once per Deps: every graph built from the same Deps uses the very
    same function objects (tests prove it)."""
    if deps.nodes is None:
        deps.nodes = make_nodes(deps)
    return deps.nodes


def build_graph(deps: Deps, *, pause_for_approval: bool = True):
    """pause_for_approval=True  (CLI, tests): after store_pending the graph pauses at an
                                interrupt and log_decision records the decision when resumed.
       pause_for_approval=False (API): the run ends after store_pending. The drafts row is the
                                source of truth and the API calls log_decision itself."""
    nodes = node_functions(deps)
    names = ["extract", "scan", "classify", "gather", "draft", "self_check", "route",
             "human_queue", "store_pending"]
    if pause_for_approval:
        names += ["approval", "log_decision"]
    g = StateGraph(State)
    for name in names:
        g.add_node(name, nodes[name])
    g.add_edge(START, "extract")
    for a, b in [("extract", "scan"), ("scan", "classify"), ("classify", "gather"),
                 ("gather", "draft"), ("draft", "self_check"), ("self_check", "route")]:
        g.add_edge(a, b)
    g.add_conditional_edges("route", lambda s: s["route"],
                            {"human": "human_queue", "pending": "store_pending"})
    g.add_edge("human_queue", END)
    if pause_for_approval:
        g.add_edge("store_pending", "approval")
        g.add_edge("approval", "log_decision")
        g.add_edge("log_decision", END)
    else:
        g.add_edge("store_pending", END)
    return g.compile(checkpointer=MemorySaver())


# ---------------------------------------------------------------- running it
def run_email(graph, email_text: str, as_of: datetime | None = None,
              thread_id: str | None = None, draft_id: int | None = None) -> dict:
    """Run the agent on a customer email. Returns the final state (+ thread_id).
    A draft that passes all checks stops at the approval step: state["draft_id"] is set and
    the row has status pending."""
    return _invoke(graph, {"trigger": "email", "email_text": email_text, "draft_id": draft_id,
                           "as_of": as_of.isoformat() if as_of else None}, thread_id)


def run_risk_alert(graph, container_no: str, as_of: datetime | None = None,
                   thread_id: str | None = None, draft_id: int | None = None) -> dict:
    return _invoke(graph, {"trigger": "risk_alert", "email_text": "", "containers": [container_no],
                           "draft_id": draft_id,
                           "as_of": as_of.isoformat() if as_of else None}, thread_id)


def _invoke(graph, payload: dict, thread_id: str | None) -> dict:
    thread_id = thread_id or uuid.uuid4().hex
    result = graph.invoke(payload, {"configurable": {"thread_id": thread_id}})
    result = dict(result)
    result.pop("__interrupt__", None)
    result["thread_id"] = thread_id
    return result


def resume(graph, thread_id: str, decision: str, reviewer_note: str | None = None,
           edited_text: str | None = None) -> dict:
    """Continue a paused run (same process). After a restart use agent.decisions.log_decision
    directly: it needs only the drafts row."""
    value = {"decision": decision, "reviewer_note": reviewer_note, "edited_text": edited_text}
    result = graph.invoke(Command(resume=value), {"configurable": {"thread_id": thread_id}})
    return dict(result)


__all__ = ["Deps", "build_graph", "make_nodes", "node_functions", "run_email",
           "run_risk_alert", "resume", "get_draft"]
