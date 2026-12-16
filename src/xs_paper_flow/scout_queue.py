"""Serial, allowlisted implementation attempts. No experiment is accepted here."""

import fcntl
import os
import re
import socket
from pathlib import Path

from . import scout_recovery as recovery
from .common import ROOT, load, save

NAME = "scout_implementation"
ERRORS = (RuntimeError, OSError, ValueError, KeyError, TypeError)


def _entries(queue):
    root = queue.resolve().parent
    entries = {}
    for item in load(queue)["tasks"]:
        key = item["id"]
        path = Path(item["experiment"]).resolve()
        if (
            not re.fullmatch("[a-z0-9-]+", key)
            or key in entries
            or path != root / key / "experiment.json"
            or load(path)["paper_id"] != key
        ):
            raise ValueError(f"Invalid queue entry: {key}")
        entries[key] = path
    return entries


def _live(run):
    owner = run / "owner.json"
    if owner.exists():
        record = load(owner)
        if record["host"] != socket.gethostname():
            return None
        pid = record["pid"]
    if (run / "codex.pid").is_file():
        pid = int((run / "codex.pid").read_text())
    elif not owner.exists():
        return None
    if not isinstance(pid, int) or not 0 < pid < 2**31:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _status(run):
    if (run / "failure.json").exists():
        return "failed"
    if not (run / "invocation.json").exists():
        active = _live(run)
        if active is False:
            return "interrupted"
        return "running" if active else "unconfirmed"
    receipt = load(run / "invocation.json")
    if receipt["returncode"] != 0:
        # A controller handoff may retain the terminal Codex event but not waitpid().
        if receipt["returncode"] is not None or receipt.get("terminal_event") != "turn.completed":
            return "failed"
        import json

        with (run / "events.jsonl").open() as stream:
            last = next(reversed(stream.readlines()), "{}")
        if json.loads(last).get("type") != "turn.completed":
            return "failed"
    result = load(run / "response.json")
    if (
        result["role"] != "gem5_implementer"
        or result["agent_auto_accept"] is not False
        or result["status"] not in ("completed", "blocked")
    ):
        return "failed"
    return result["status"]


def latest(path):
    attempts = [(1, path.parent / NAME)] if (path.parent / NAME).exists() else []
    for run in path.parent.glob(NAME + ".attempt-*"):
        suffix = run.name.rsplit("-", 1)[-1]
        if suffix.isdigit() and int(suffix) >= 2:
            attempts.append((int(suffix), run))
    if not attempts:
        return dict(attempt=0, status="queued")
    n, run = max(attempts)
    try:
        info = dict(attempt=n, run=str(run), status=_status(run))
        if (run / "decision.json").is_file():
            decision = load(run / "decision.json")
            info.update(action=decision["action"], kind=decision["kind"])
            if info["action"] != "done" and info["status"] == "completed":
                info["status"] = "blocked"
        return info
    except ERRORS as exc:
        return dict(attempt=n, run=str(run), status="unconfirmed", error=str(exc))


def snapshot(queue):
    return _snapshot(_entries(queue))


def _snapshot(entries):
    return dict(tasks=[dict(id=k, **latest(p)) for k, p in entries.items()], agent_auto_accept=False)


def outstanding(calls):
    latest_by_id = {c["id"]: c for c in calls}
    return any(c["status"] != "completed" and c.get("action") != "defer" for c in latest_by_id.values())


def dispatch(queue, trusted, reviews, limit, retry_ids, worker):
    """Consume at most limit calls. Reopening a queue skips existing attempts by default."""
    queue = Path(queue).resolve()
    if not queue.is_relative_to(ROOT / "experiments") or limit < 1:
        raise ValueError("Use a prepared repository queue and a positive implementation budget")
    if not isinstance(trusted, list) or not trusted or not set(retry_ids) <= set(trusted):
        raise ValueError("Explicit implement_ids required, including all retries")
    calls = []
    with (queue.parent / ".implementation.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Implementation queue already running") from exc
        entries = _entries(queue)
        if set(retry_ids) - entries.keys():
            raise ValueError("Unknown retry id")
        if reviews is None:
            from .scout_review import collect

            reviews = collect(queue)
        # Explicit recovery takes precedence over fresh work under a small budget.
        for key in sorted(entries, key=lambda k: k not in retry_ids):
            path = entries[key]
            if key not in trusted:
                continue
            previous = latest(path)
            action = previous.get("action")
            if previous["status"] == "completed" or action == "defer":
                continue
            if previous["attempt"] and (
                key not in retry_ids or previous["status"] not in ("failed", "blocked", "interrupted")
            ):
                calls.append(dict(id=key, **previous, held=True))
                break
            if reviews[key]["status"] not in ("analyzed", "queued"):
                calls.append(dict(id=key, status="blocked", reason="review:" + reviews[key]["status"]))
                break
            while limit:
                n = previous["attempt"] + 1
                run = path.parent / (NAME if n == 1 else f"{NAME}.attempt-{n}")
                run.mkdir(exist_ok=False)
                save(run / "owner.json", dict(pid=os.getpid(), host=socket.gethostname(), attempt=n))
                if previous["attempt"]:
                    old = Path(previous["run"]) / "decision.json"
                    save(run / "repair.json", load(old) if old.exists() else previous)
                limit -= 1
                save(queue.parent / "implementations.json", _snapshot(entries))
                try:
                    worker(path, run)
                    if _status(run) not in ("completed", "blocked"):
                        raise RuntimeError("Missing or invalid implementation receipt")
                    action = recovery.assess(run)["action"]
                except ERRORS as exc:
                    save(run / "failure.json", dict(error=str(exc), agent_auto_accept=False))
                    # A transport failure is not a compiler diagnosis. Inspect local evidence.
                    try:
                        action = recovery.assess(run, error=str(exc))["action"]
                    except ERRORS:
                        action = "hold"
                previous = latest(path)
                calls.append(dict(id=key, **previous))
                save(queue.parent / "implementations.json", _snapshot(entries))
                if action != "repair":
                    break
            if not limit or action not in ("done", "defer"):
                break
    return calls
