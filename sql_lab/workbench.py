"""Restricted free-SQL practice, separate from the fixed-template executor."""

from collections import OrderedDict
from copy import deepcopy
import ctypes
from functools import lru_cache
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import selectors
import signal
import struct
import subprocess
import sys
from threading import Event, Lock
from time import monotonic

from course_content.sql_tasks import SCENARIOS, VERSION, _dataset, _get_task, _validate_dataset_args
from sql_lab.input_rules import sql_error as _sql_error
from sql_lab.query_worker import MAX_REQUEST_BYTES, MAX_RESULT_BYTES, MEMORY_BYTES, WORKER_SECONDS, _same_result


WALL_SECONDS = WORKER_SECONDS + 0.5
_WORKER = Path(__file__).with_name("query_worker.py").resolve()


def dataset_view(task_id: str, scenario: str = "sample", seed: int = 0) -> dict:
    return _dataset(task_id, scenario, seed)


def _failure(status: str, error: str) -> dict:
    return {"status": status, "columns": [], "rows": [], "row_count": 0, "error": error}


@lru_cache(maxsize=1)
def _mac_libproc():
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                     ctypes.c_void_p, ctypes.c_int]
    library.proc_pidinfo.restype = ctypes.c_int
    return library


def _resident_bytes(pid: int) -> int:
    if sys.platform == "darwin":
        # PROC_PIDTASKINFO starts with virtual_size, resident_size (uint64_t).
        buffer = ctypes.create_string_buffer(1024)
        length = _mac_libproc().proc_pidinfo(pid, 4, 0, buffer, len(buffer))
        if length < 16:
            raise OSError("memory_monitor_unavailable")
        return struct.unpack_from("=QQ", buffer.raw)[1]
    if sys.platform == "linux":
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    raise OSError("unsupported_platform")


def _reap(process: subprocess.Popen) -> None:
    try:
        if process.poll() is None:
            # Own session/process group; never target the API's process group.
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # Darwin can report EPERM when the child exits between poll and killpg.
        # The worker's independent deadline still applies if it is not yet dead.
        process.wait(timeout=WORKER_SECONDS + 0.5)
    finally:
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()


def _send_request(process, data, deadline, cancel_event):
    """Write every byte before starting receive-only communicate() timeouts.

    The worker reads one bounded frame up to EOF before replying. A timed-out
    communicate(input=...) followed by communicate(input=None) can leave a pipe
    partially written on CPython 3.11. Keep our own offset instead. The first
    receive-only communicate() will flush the empty Python buffer and send EOF.
    """
    view = memoryview(data)
    fd = process.stdin.fileno()
    os.set_blocking(fd, False)
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_WRITE)
        while view:
            if cancel_event is not None and cancel_event.is_set():
                return _failure("timeout", "query_cancelled")
            remaining = deadline - monotonic()
            if remaining <= 0:
                return _failure("timeout", "query_timeout")
            if not selector.select(timeout=min(.025, remaining)):
                if _resident_bytes(process.pid) > MEMORY_BYTES:
                    return _failure("error", "memory_limit_exceeded")
                continue
            try:
                count = os.write(fd, view)
            except BlockingIOError:
                continue
            if count <= 0:
                return _failure("error", "worker_error")
            view = view[count:]
    return None


def _worker_result(payload: dict, output: bytes, *, timed_out: bool = False) -> dict:
    """Only complete frames before a timeout are evidence. Never retry student SQL."""
    error = _failure("error", "worker_error")
    timeout = _failure("timeout", "query_timeout")
    if len(output) > MAX_RESULT_BYTES + 8192:
        return error
    mode = payload.get("mode")
    if mode not in ("audit", "verify"):
        result = timeout if timed_out else json.loads(output)
        return result if isinstance(result, dict) else error

    # The last bytes may be a torn write. On normal exit the final response
    # is mandatory. A rejection or infrastructure error invalidates the batch.
    *frames, tail = output.split(b"\n")
    final = timeout if timed_out else json.loads(tail)
    if not isinstance(final, dict):
        return error
    if timed_out and not frames:
        return timeout
    if not timed_out and final.get("status") in ("error", "rejected", "timeout"):
        return final
    count = len(payload["fixtures"])
    if len(frames) >= count:
        return error
    completed = [json.loads(frame) for frame in frames]
    if not timed_out:
        completed.append(final)
    features = completed[0].get("features") if isinstance(completed[0], dict) else None
    if not isinstance(features, list) or any(not isinstance(frame, dict) or frame.get("features") != features
                                             for frame in completed):
        return error
    if mode == "verify":
        for index, frame in enumerate(completed):
            if type(frame.get("matched")) is not int or "terminal" not in frame:
                return error
            if frame["terminal"] is not None:
                # A counterexample or query error must be the final response.
                return final if index == len(frames) and frame["matched"] == index else error
            if frame["matched"] != index + 1:
                return error
        if timed_out:
            return {"features": features, "matched": len(frames), "terminal": timeout}
        return final if len(completed) == count else error
    results = []
    for frame in completed:
        items = frame.get("results")
        if (not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
                or items[0].get("status") not in ("ok", "error", "rejected", "timeout")):
            return error
        results.append(items[0])
    if timed_out:
        results.extend(timeout.copy() for _ in range(count - len(results)))
    if len(results) != count:
        return error
    return {"features": features, "results": results}


def _invoke(payload: dict, *, cancel_event: Event | None = None) -> dict:
    if cancel_event is not None and cancel_event.is_set():
        return _failure("timeout", "query_cancelled")
    spec = importlib.util.find_spec("sqlglot")
    if spec is None or spec.origin is None:
        return _failure("error", "sql_parser_unavailable")
    if sys.platform not in ("darwin", "linux"):
        return _failure("error", "sandbox_unavailable")
    # Test the RSS monitor before spawning. Darwin's address-space rlimit is
    # unusable; external RSS checks plus SQLite's hard heap cap are mandatory.
    try:
        _resident_bytes(os.getpid())
    except (OSError, ValueError, IndexError):
        return _failure("error", "sandbox_unavailable")
    parser_directory = str(Path(spec.origin).parent.parent)
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()
    if len(data) > MAX_REQUEST_BYTES:
        return _failure("error", "request_too_large")
    deadline = monotonic() + WALL_SECONDS
    process = None
    try:
        if cancel_event is not None and cancel_event.is_set():
            return _failure("timeout", "query_cancelled")
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", str(_WORKER), parser_directory],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd="/", env={}, close_fds=True, start_new_session=True,
        )
        failure = _send_request(process, data, deadline, cancel_event)
        if failure is not None:
            return failure
        output = b""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return _failure("timeout", "query_cancelled")
            remaining = deadline - monotonic()
            if remaining <= 0:
                return _worker_result(payload, output, timed_out=True)
            try:
                output, _ = process.communicate(timeout=min(0.025, remaining))
                break
            except subprocess.TimeoutExpired as exc:
                # communicate() reports the entire prefix read so far.
                output = exc.output or b""
                try:
                    if _resident_bytes(process.pid) > MEMORY_BYTES:
                        return _failure("error", "memory_limit_exceeded")
                except (OSError, ValueError, IndexError):
                    # A disappearing task can precede its waitpid notification.
                    # For a still-live process re-sample before failing closed.
                    # Never continue a live query with no memory monitoring.
                    try:
                        process.wait(timeout=max(0, min(.05, deadline - monotonic())))
                    except subprocess.TimeoutExpired:
                        try:
                            if _resident_bytes(process.pid) > MEMORY_BYTES:
                                return _failure("error", "memory_limit_exceeded")
                        except (OSError, ValueError, IndexError):
                            if process.poll() is None:
                                return _failure("error", "sandbox_unavailable")
        if cancel_event is not None and cancel_event.is_set():
            return _failure("timeout", "query_cancelled")
        if process.returncode in (74, -signal.SIGXCPU, -signal.SIGKILL):
            return _worker_result(payload, output, timed_out=True)
        if process.returncode == 73:
            return _failure("error", "memory_limit_exceeded")
        if process.returncode != 0:
            return _failure("error", "worker_error")
        return _worker_result(payload, output)
    except (OSError, ValueError, subprocess.SubprocessError):
        return _failure("error", "worker_error")
    finally:
        # Also runs on KeyboardInterrupt, cancellation exceptions and failures.
        if process is not None:
            _reap(process)


def inspect_sql(task_id: str, sql: str) -> dict:
    """Validate syntax and the permitted subset (not output correctness)."""
    try:
        task = _get_task(task_id)
    except ValueError as exc:
        return {"valid": False, "error": str(exc)}
    error = _sql_error(sql)
    if error:
        return {"valid": False, "error": error}
    result = _invoke({"mode": "inspect", "sql": sql,
                      "tables": [table.view([]) for table in task.tables],
                      "ddl": [table.ddl for table in task.tables],
                      "allowed_tables": [table.name for table in task.tables]})
    valid = result.get("valid") is True and result.get("error") is None
    return {"valid": valid, "error": None if valid else result.get("error") or "worker_error"}


def _finish(result: dict, task_id: str, scenario: str, seed: int, start: float) -> dict:
    # Error metadata is normalized too: invalid arbitrary objects cannot enter
    # JSON fingerprints. No SQL (including the trusted answer) is serialized.
    scenario = scenario if isinstance(scenario, str) and scenario in SCENARIOS else "sample"
    seed = seed if type(seed) is int and 0 <= seed <= 2**31 - 1 else 0
    task_key = task_id if isinstance(task_id, str) and len(task_id) <= 64 else ""
    body = {**result, "scenario": scenario, "seed": seed}
    digest = sha256(json.dumps({"task_id": task_key, **body}, sort_keys=True,
                               ensure_ascii=True, allow_nan=False).encode()).hexdigest()
    return {**body, "elapsed_ms": round((monotonic() - start) * 1000, 3), "fingerprint": digest}


def run_query(task_id: str, sql: str, scenario: str = "sample", seed: int = 0,
              *, cancel_event: Event | None = None) -> dict:
    start = monotonic()
    if cancel_event is not None and cancel_event.is_set():
        return _finish(_failure("timeout", "query_cancelled"), task_id, scenario, seed, start)
    try:
        task = _get_task(task_id)
        _validate_dataset_args(scenario, seed)
        error = _sql_error(sql)
        if error:
            raise ValueError(error)
    except ValueError as exc:
        return _finish(_failure("rejected", str(exc)), task_id, scenario, seed, start)
    dataset = _dataset(task_id, scenario, seed)
    result = _invoke({"mode": "query", "sql": sql, "tables": dataset["tables"],
                      "report_features": bool(task.required_features or task.forbidden_features),
                      "ddl": [table.ddl for table in task.tables],
                      "allowed_tables": [table.name for table in task.tables]}, cancel_event=cancel_event)
    return _finish(result, task_id, scenario, seed, start)


# Cache only deterministic, successful results for server-authored references.
# Each worker process has its own bounded cache. Never retain a user's SQL,
# cancellation event or a mutable result shared with an API response.
_BATCH_REMAINING = True  # Disabled only by the paired offline benchmark.
_REFERENCE_LIMIT = 512
_references = OrderedDict()
_reference_lock = Lock()


def _cached_reference(task, scenario, seed):
    key = (VERSION, task.id, task.reference_sql, scenario, seed)
    with _reference_lock:
        if key in _references:
            _references.move_to_end(key)
            return deepcopy(_references[key])
    return None


def _store_reference(task, scenario, seed, result, cancel_event):
    if result["status"] != "ok" or (cancel_event and cancel_event.is_set()):
        return
    key = (VERSION, task.id, task.reference_sql, scenario, seed)
    with _reference_lock:
        _references[key] = deepcopy(result)
        _references.move_to_end(key)
        if len(_references) > _REFERENCE_LIMIT:
            _references.popitem(last=False)


def _reference_result(task, scenario, seed, cancel_event):
    cached = _cached_reference(task, scenario, seed)
    if cached is not None:
        return cached
    result = run_query(task.id, task.reference_sql, scenario, seed, cancel_event=cancel_event)
    _store_reference(task, scenario, seed, result, cancel_event)
    return result


def _check_remaining(task, sql, scenarios, seed, cancel_event):
    """After one successful comparison, amortize startup across the remaining fixtures.

    The two SQL programs stay in separate processes. Every scenario creates a
    fresh SQLite connection and the student worker stops at the first difference.
    A missing/incomplete result never counts as a match.
    """
    tables = {s: _dataset(task.id, s, seed)["tables"] for s in scenarios}
    schema = {"allowed_tables": [t.name for t in task.tables], "ddl": [t.ddl for t in task.tables]}
    refs = {s: _cached_reference(task, s, seed) for s in scenarios}
    missing = [s for s in scenarios if refs[s] is None]
    report_features = bool(task.required_features or task.forbidden_features)
    if missing:
        started = monotonic()
        result = _invoke({**schema, "mode": "audit", "sql": task.reference_sql,
                          "fixtures": [tables[s] for s in missing]}, cancel_event=cancel_event)
        data = result.get("results", [])
        if len(data) != len(missing) or any(r["status"] != "ok" for r in data):
            return 0, _failure("error", "reference_execution_failed"), None
        for s, item in zip(missing, data, strict=True):
            if report_features:
                item = {**item, "features": result["features"]}
            refs[s] = _finish(item, task.id, s, seed, started)
            _store_reference(task, s, seed, refs[s], cancel_event)

    expected = [{"columns": [None]*len(refs[s]["columns"]), "rows": refs[s]["rows"]} for s in scenarios]
    payload = {**schema, "mode": "verify", "sql": sql, "fixtures": list(tables.values()),
               "ordered": task.ordered, "expected": expected}
    started = monotonic()
    result = _invoke(payload, cancel_event=cancel_event)
    if "matched" not in result:
        failure = (result if result.get("status") in {"error", "timeout", "rejected"}
                   else _failure("error", "worker_error"))
        return 0, failure, None
    n = result["matched"]
    terminal = result.get("terminal")
    if (type(n) is not int or not 0 <= n <= len(scenarios) or "terminal" not in result
            or (n == len(scenarios)) != (terminal is None)
            or (terminal is not None and (not isinstance(terminal, dict)
                                         or terminal.get("status") not in {"ok", "error", "timeout", "rejected"}))):
        return 0, _failure("error", "worker_error"), None
    if terminal is None:
        return n, None, None
    scenario = scenarios[n]
    if report_features and terminal["status"] == "ok":
        terminal = {**terminal, "features": result["features"]}
    return n, _finish(terminal, task.id, scenario, seed, started), refs[scenario]


_FEATURE_NAMES = {"subquery": "读取表的子查询", "group_by": "GROUP BY", "left_join": "LEFT JOIN",
                  "having": "HAVING", "order_by": "ORDER BY", "distinct": "DISTINCT", "join": "JOIN"}


def _requirements(task, query):
    if not task.required_features and not task.forbidden_features:
        return None
    observed = set(query["features"])
    missing = sorted(set(task.required_features) - observed)
    forbidden = sorted(set(task.forbidden_features) & observed)
    notes = []
    for names, label in ((missing, "请使用"), (forbidden, "请避免使用")):
        if names:
            notes.append(label + "、".join(_FEATURE_NAMES[name] for name in names))
    return {"missing": missing, "forbidden": forbidden, "observed": sorted(observed),
            "allow_alternative": task.allow_alternative, "satisfied": not notes,
            "hint": "，".join(notes)}


def evaluate(task_id: str, sql: str, scenarios=None, seed: int = 0,
             *, cancel_event: Event | None = None) -> dict:
    """Return the first concrete counterexample, never a proof of equivalence."""
    try:
        task = _get_task(task_id)
        chosen = list(SCENARIOS) if scenarios is None else scenarios
        if (not isinstance(chosen, (list, tuple)) or not 1 <= len(chosen) <= len(SCENARIOS)
                or any(not isinstance(s, str) or s not in SCENARIOS for s in chosen)
                or len(set(chosen)) != len(chosen)):
            raise ValueError("invalid_scenarios")
        for scenario in chosen:
            _validate_dataset_args(scenario, seed)
    except ValueError as exc:
        return {"status": "rejected", "passed": False, "checked": 0, "total": 0,
                "counterexample": None, "message": str(exc), "query_result": None}
    checked = 0
    first_result = None

    def cancelled() -> dict:
        return {"status": "timeout", "passed": False, "checked": checked, "total": len(chosen),
                "counterexample": None, "message": "query_cancelled", "query_result": first_result}

    while checked < len(chosen):
        if cancel_event is not None and cancel_event.is_set():
            return cancelled()
        expected = None
        if checked == 1 and 2 <= len(chosen)-checked <= 5 and _BATCH_REMAINING:
            matched, actual, expected = _check_remaining(task, sql, chosen[checked:], seed, cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                return cancelled()
            checked += matched
            if actual is None:
                break
            scenario = chosen[checked]
        else:
            scenario = chosen[checked]
            actual = run_query(task_id, sql, scenario, seed, cancel_event=cancel_event)
        if first_result is None:
            first_result = actual
        if actual["status"] != "ok":
            return {"status": actual["status"], "passed": False, "checked": checked,
                    "total": len(chosen), "counterexample": None,
                    "message": actual["error"], "query_result": first_result}
        if cancel_event is not None and cancel_event.is_set():
            return cancelled()
        if expected is None:
            expected = _reference_result(task, scenario, seed, cancel_event)
        if (expected.get("error") == "query_cancelled"
                or (cancel_event is not None and cancel_event.is_set())):
            return cancelled()
        if expected["status"] != "ok":
            return {"status": "error", "passed": False, "checked": checked, "total": len(chosen),
                    "counterexample": None, "message": "reference_execution_failed",
                    "query_result": first_result}
        checked += 1
        requirements = _requirements(task, actual)
        if not _same_result(actual, expected, task.ordered):
            return {"status": "mismatch", "passed": False, "checked": checked,
                    "requirements": requirements, "total": len(chosen),
                    "counterexample": {"scenario": scenario, "seed": seed,
                                       "tables": _dataset(task_id, scenario, seed)["tables"],
                                       "actual": actual, "expected": expected},
                    "message": "发现反例：请对照输入表、重复次数、NULL 与要求的行顺序。",
                    "query_result": first_result}
    if requirements and not requirements["satisfied"] and not requirements["allow_alternative"]:
        return {"status": "requirement_mismatch", "passed": False, "checked": checked, "total": len(chosen),
                "requirements": requirements, "counterexample": None, "query_result": first_result,
                "message": f"所选场景的结果一致，但未满足题目指定的方法。{requirements['hint']}。"}
    return {"status": "passed", "passed": True, "checked": checked, "total": len(chosen),
            "requirements": requirements,
            "counterexample": None, "message": "通过所选有限场景；这不构成 SQL 等价性的证明。",
            "query_result": first_result}
