"""Read agent state on the SSH host. Only summaries and connection IDs go to stdout."""

import ctypes
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys
import time

HOME = Path.home()
LINUX = sys.platform.startswith("linux")
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")
BOOT = 0
if LINUX:
    with open("/proc/stat") as stat:
        BOOT = int(next(line.split()[1] for line in stat if line.startswith("btime ")))

PREFIX = "AGENT-MONITOR-SSH-1 "
EXCLUDED_CODEX = {"app-server", "exec", "e", "mcp-server", "mcp", "login", "logout", "proto"}
tails = {}


def read_object(path):
    try:
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def epoch(value, default=0):
    if isinstance(value, (float, int)):
        return value / 1000 if value > 10**11 else value
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return default


def number(value):
    return value if isinstance(value, int) else 0


def string(value):
    return value[:500] if isinstance(value, str) else ""


def command(*args):
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=2,
                                       text=True, errors="replace", env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""


def process_table():
    result = {}
    if LINUX:
        for path in Path("/proc").iterdir():
            if not path.name.isdecimal():
                continue
            try:
                if path.stat().st_uid != os.getuid():
                    continue
                stat = (path / "stat").read_text(errors="replace")
                end = stat.rindex(")")
                fields = stat[end + 2:].split()
                if fields[0] in ("Z", "X"):
                    continue
                pid = int(path.name)
                result[pid] = (
                    int(fields[1]), stat[stat.index("(") + 1:end],
                    fields[4] != "0" and fields[2] == fields[5] and fields[0] not in ("T", "t"),
                    BOOT + int(fields[19]) / CLOCK_TICKS,
                )
            except (OSError, ValueError, IndexError):
                continue
    else:
        output = command("/bin/ps", "-axo", "uid=,pid=,ppid=,stat=,tty=,lstart=,comm=")
        for line in output.splitlines():
            parts = line.split(None, 10)
            if len(parts) != 11 or parts[0] != str(os.getuid()) or parts[3].startswith(("Z", "T")):
                continue
            try:
                started = time.mktime(time.strptime(" ".join(parts[5:10]), "%a %b %d %H:%M:%S %Y"))
                result[int(parts[1])] = (int(parts[2]), os.path.basename(parts[10]),
                                         "+" in parts[3] and parts[4] != "??", started)
            except ValueError:
                continue
    return result


def mac_process_arguments(pid):
    # Darwin's CTL_KERN/KERN_PROCARGS2 returns argc, executable, argv, then env.
    sysctl = ctypes.CDLL(None).sysctl
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t()
    if sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return [], {}
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        return [], {}
    raw = buffer.raw[:size.value]
    argc = struct.unpack_from("i", raw)[0]
    end_of_exe = raw.find(b"\0", 4)
    if argc < 0 or end_of_exe < 0:
        return [], {}
    values = raw[end_of_exe + 1:].lstrip(b"\0").decode(errors="replace").split("\0")
    return values[:argc], dict(value.split("=", 1) for value in values[argc:] if "=" in value)


def argv(pid):
    if not LINUX:
        return mac_process_arguments(pid)[0]
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return []


def is_tool(pid, name, tool):
    return name == tool or any(os.path.basename(arg) in (tool, tool + ".js")
                               for arg in argv(pid)[:3])


def cwd(pid):
    if LINUX:
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""
    output = command("/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn")
    return next((line[1:] for line in output.splitlines() if line.startswith("n")), "")


def environment(pid):
    if LINUX:
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
        except OSError:
            return {}
        return dict(item.split("=", 1) for item in raw.split("\0") if "=" in item)
    return mac_process_arguments(pid)[1]


def connections(pid, processes):
    """Find the login transport, including SSH clients attached to a remote tmux session."""
    env = environment(pid)
    result = set()
    if env.get("TMUX") and env.get("TMUX_PANE"):
        socket = env["TMUX"].rsplit(",", 2)[0]
        tmux = ("tmux", "-S", socket)
        session_ids = set(command(*tmux, "list-panes", "-a", "-f",
                                  f"#{{==:#{{pane_id}},{env['TMUX_PANE']}}}", "-F", "#{session_id}").split())
        for line in command(*tmux, "list-clients", "-F", "#{session_id} #{client_pid}").splitlines():
            session_id, _, client = line.partition(" ")
            if session_id in session_ids and client.isdecimal():
                connection = environment(int(client)).get("SSH_CONNECTION")
                if connection:
                    result.add(connection)
        # A pane's inherited SSH_CONNECTION can belong to a long-disconnected client.
        return sorted(result)
    for _ in range(20):
        connection = env.get("SSH_CONNECTION")
        if connection:
            return [connection]
        if pid not in processes or processes[pid][0] <= 1:
            break
        pid = processes[pid][0]
        env = environment(pid)
    return []


def update_tail(path, provider, consume):
    """Keep the accumulated fields and resume at the last complete JSONL record."""
    key = (path, provider)
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            identity = (stat.st_dev, stat.st_ino)
            old_identity, offset, fields, _ = tails.get(key, (None, 0, {}, 0))
            if identity != old_identity or stat.st_size < offset:
                offset, fields = 0, {}
            stream.seek(offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                offset += len(line)
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        consume(fields, item)
                except (ValueError, TypeError, AttributeError):
                    continue
            tails[key] = (identity, offset, fields, time.monotonic())
            return fields
    except OSError:
        return {}


def claude_record(fields, item):
    kind = item.get("type")
    if kind in ("custom-title", "ai-title"):
        key = "customTitle" if kind == "custom-title" else "aiTitle"
        fields[key] = string(item.get(key) or item.get("title"))
    elif kind == "last-prompt":
        fields.setdefault("prompt", string(item.get("lastPrompt")))
    elif kind == "api-request":
        params = item.get("params") or {}
        fields["effort"] = string((params.get("output_config") or {}).get("effort"))
        if any(str(beta).startswith("context-1m") for beta in params.get("betas") or []):
            fields["ctxmax"] = 1000000
    elif not item.get("isSidechain"):
        if kind == "system" and item.get("subtype") == "turn_duration":
            fields["active"] = fields.get("active", 0) + number(item.get("durationMs")) / 1000
            fields["ran"] = True
        elif kind == "assistant":
            message = item.get("message") or {}
            totals = message.get("usage")
            if not isinstance(totals, dict):
                return
            tin = sum(number(totals.get(key)) for key in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            tout = number(totals.get("output_tokens"))
            counts = fields.setdefault("messages", {})
            identifier = message.get("id") or item.get("uuid")
            old_in, old_out = counts.get(identifier, (0, 0))
            if identifier:
                counts[identifier] = tin, tout
            fields["tin"] = fields.get("tin", 0) + tin - old_in
            fields["tout"] = fields.get("tout", 0) + tout - old_out
            fields["ctx"] = tin + tout
            fields["ran"] = True
            if message.get("model") and message["model"] != "<synthetic>":
                fields["model"] = string(message["model"])


def claude(processes, now):
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
    defaults = read_object(root / "settings.json")
    for path in (root / "sessions").glob("*.json"):
        raw = read_object(path)
        pid = number(raw.get("pid")) or (int(path.stem) if path.stem.isdecimal() else 0)
        info = processes.get(pid)
        if not info or not info[2] or raw.get("kind", "interactive") != "interactive":
            continue
        if not is_tool(pid, info[1], "claude"):
            continue
        workdir = string(raw.get("cwd")) or cwd(pid)
        identifier = raw.get("sessionId")
        fields = {}
        if isinstance(identifier, str) and re.fullmatch(r"[\w-]+", identifier):
            project = re.sub(r"[^a-zA-Z0-9-]", "-", workdir)
            projects = root / "projects"
            transcript = projects / project / (identifier + ".jsonl")
            if not transcript.is_file():
                transcript = next(projects.glob("*/" + identifier + ".jsonl"), transcript)
            fields = update_tail(transcript, "claude", claude_record)
        started = epoch(raw.get("startedAt"), info[3])
        since = epoch(raw.get("statusUpdatedAt"), started)
        status = raw.get("status")
        state = {"waiting": "input", "busy": "working", "shell": "working"}.get(
            status, "done" if fields.get("ran") else "ready")
        waiting = ""
        if state == "input":
            wait = str(raw.get("waitingFor", "")).lower()
            waiting = "question" if "question" in wait or "askuser" in wait else "permission"
        model = fields.get("model") or string(defaults.get("model"))
        active = fields.get("active", 0) + (max(0, now - since) if state == "working" else 0)
        ctxmax = 1000000 if "[1m]" in model.lower() or fields.get("ctx", 0) > 200000 else fields.get("ctxmax", 200000)
        yield session("claude", pid, workdir, started, fields, state=state, waiting=waiting,
                      since=since, active=active, ctxmax=ctxmax, model=model,
                      effort=fields.get("effort") or string(defaults.get("effortLevel")),
                      title=fields.get("customTitle") or fields.get("aiTitle") or fields.get("prompt", ""))


def start_turn(fields, ts):
    fields.update(state="working", since=ts, turn=ts)


def end_turn(fields, ts):
    started = fields.pop("turn", None)
    if started is not None:
        fields["active"] = fields.get("active", 0) + max(0, ts - started)
    fields.update(state="done", since=ts)


def codex_record(fields, item):
    payload = item.get("payload") or {}
    ts = epoch(item.get("timestamp"))
    if item.get("type") == "turn_context":
        fields["model"] = string(payload.get("model")) or fields.get("model", "")
        fields["effort"] = string(payload.get("effort")) or fields.get("effort", "")
    if item.get("type") != "event_msg":
        return
    kind = payload.get("type")
    if kind == "task_started":
        start_turn(fields, ts)
        if number(payload.get("model_context_window")) > 0:
            fields["ctxmax"] = payload["model_context_window"]
    elif kind in ("task_complete", "turn_aborted"):
        end_turn(fields, ts)
    elif kind == "user_message":
        fields.setdefault("title", string(payload.get("message")))
    elif kind == "token_count" and isinstance(payload.get("info"), dict):
        info = payload["info"]
        total = info.get("total_token_usage") or {}
        last = info.get("last_token_usage") or {}
        fields.update(tin=number(total.get("input_tokens")), tout=number(total.get("output_tokens")),
                      ctx=number(last.get("total_tokens")))
        if number(info.get("model_context_window")) > 0:
            fields["ctxmax"] = info["model_context_window"]


def rollout_paths(pid, children):
    queue = [pid]
    seen = set()
    while queue and len(seen) < 32:
        current = queue.pop()
        if current in seen:
            continue
        seen.add(current)
        queue.extend(children.get(current, []))
        if LINUX:
            try:
                paths = []
                for fd in Path(f"/proc/{current}/fd").iterdir():
                    try:
                        paths.append(os.readlink(fd))
                    except OSError:
                        continue
            except OSError:
                continue
        else:
            output = command("/usr/sbin/lsof", "-p", str(current), "-Fn")
            paths = [line[1:] for line in output.splitlines() if line.startswith("n")]
        yield from (Path(path) for path in paths if "/rollout-" in path and path.endswith(".jsonl"))


def codex(processes, now):
    candidates = {}
    children = {}
    for pid, (parent, name, foreground, started) in processes.items():
        children.setdefault(parent, []).append(pid)
        if foreground and codex_name(name) and not codex_name(processes.get(parent, (0, ""))[1]):
            if not EXCLUDED_CODEX.intersection(argv(pid)[1:]):
                candidates[pid] = (cwd(pid), started)
    if not candidates:
        return
    root = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
    rows = {}
    try:
        db = sqlite3.connect((root / "state_5.sqlite").as_uri() + "?mode=ro", uri=True, timeout=0.15)
        try:
            db.row_factory = sqlite3.Row
            columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
            filters = []
            if "archived" in columns:
                filters.append("archived = 0")
            if "agent_role" in columns:
                filters.append("(agent_role IS NULL OR agent_role = '')")
            if "source" in columns:
                filters.append("(source = 'cli' OR originator = 'codex-tui')" if "originator" in columns else "source = 'cli'")
            where = "".join(" AND " + rule for rule in filters)
            for directory in {directory for directory, _ in candidates.values()}:
                rows[directory] = [dict(row) for row in db.execute(
                    "SELECT * FROM threads WHERE cwd = ?" + where + " ORDER BY updated_at DESC LIMIT 32",
                    (directory,))]
        finally:
            db.close()
    except (sqlite3.Error, ValueError):
        pass

    assignments = {}
    claimed = set()
    for pid in candidates:
        path = next((candidate for candidate in rollout_paths(pid, children) if candidate not in claimed), None)
        if path:
            claimed.add(path)
            assignments[pid] = path
    for pid, (directory, started) in sorted(candidates.items(), key=lambda pair: pair[1][1], reverse=True):
        options = rows.get(directory, [])
        path = assignments.get(pid)
        thread = {}
        if path:
            thread = next((row for row in options if row.get("rollout_path") == str(path)), {})
        else:
            for row in options:
                rollout = row.get("rollout_path")
                if not rollout or epoch(row.get("updated_at")) < started - 2:
                    continue
                candidate = Path(rollout)
                if candidate not in claimed:
                    path, thread = candidate, row
                    claimed.add(path)
                    break
        fields = update_tail(path, "codex", codex_record) if path else {}
        active = fields.get("active", 0)
        if "turn" in fields:
            active += max(0, now - fields["turn"])
        yield session("codex", pid, directory, started, fields, active=active,
                      ctxmax=fields.get("ctxmax", 272000),
                      title=string(thread.get("title") or fields.get("title") or thread.get("first_user_message")),
                      model=fields.get("model") or string(thread.get("model")),
                      effort=fields.get("effort") or string(thread.get("reasoning_effort")))


def codex_name(name):
    return name == "codex" or (name.startswith("codex-") and name != "agent-monitor-hook")


def copilot_record(fields, item):
    data = item.get("data") or {}
    if data.get("agentId") or data.get("parentToolCallId") or item.get("agentId"):
        return
    ts = epoch(item.get("timestamp"))
    kind = item.get("type")
    pending = fields.setdefault("pending", {})
    if kind == "user.message":
        start_turn(fields, ts)
        fields.setdefault("title", string(data.get("content")))
    elif kind == "assistant.turn_start":
        start_turn(fields, ts)
    elif kind in ("assistant.turn_end", "abort", "session.shutdown"):
        end_turn(fields, ts)
        if kind != "assistant.turn_end":
            pending.clear()
    elif kind == "permission.requested" and data.get("requestId"):
        pending[data["requestId"]] = (ts, "permission")
    elif kind == "permission.completed":
        pending.pop(data.get("requestId"), None)
    elif kind == "tool.execution_start" and data.get("toolName") in ("ask_user", "ask_user_question"):
        if data.get("toolCallId"):
            pending[data["toolCallId"]] = (ts, "question")
    elif kind == "tool.execution_complete":
        pending.pop(data.get("toolCallId"), None)
    elif kind == "session.usage_record":
        totals = data.get("usage") or data
        tin, tout = number(totals.get("inputTokens")), number(totals.get("outputTokens"))
        fields.update(tin=fields.get("tin", 0) + tin, tout=fields.get("tout", 0) + tout,
                      ctx=tin + tout, ctxmax=number(totals.get("maxPromptTokens")) or fields.get("ctxmax", 200000))
        if totals.get("model"):
            fields["model"] = string(totals["model"])
    elif kind in ("session.start", "session.model_change"):
        fields["model"] = string(data.get("selectedModel") or data.get("newModel")) or fields.get("model", "")
        fields["effort"] = string(data.get("reasoningEffort")) or fields.get("effort", "")


def copilot(processes, now):
    root = HOME / ".copilot/session-state"
    selected = {}
    for lock in root.glob("*/inuse.*.lock"):
        identifier = lock.name.split(".")[1]
        if not identifier.isdecimal():
            continue
        pid = int(identifier)
        info = processes.get(pid)
        if not info or not info[2] or not is_tool(pid, info[1], "copilot"):
            continue
        path = lock.parent / "events.jsonl"
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = 0
        if pid not in selected or selected[pid][0] < modified:
            selected[pid] = (modified, path)
    for pid, (_, path) in selected.items():
        fields = update_tail(path, "copilot", copilot_record)
        active = fields.get("active", 0)
        if "turn" in fields:
            active += max(0, now - fields["turn"])
        pending = fields.get("pending") or {}
        if pending:
            since, waiting = min(pending.values())
            status = dict(state="input", since=since, waiting=waiting)
        else:
            status = {}
        yield session("copilot", pid, cwd(pid), processes[pid][3], fields,
                      active=active, ctxmax=fields.get("ctxmax", 200000), **status)


def session(kind, pid, directory, started, fields, **overrides):
    result = dict(kind=kind, pid=pid, cwd=directory, started=started, waiting="")
    for key in ("title", "model", "effort"):
        result[key] = fields.get(key, "")
    for key in ("active", "ctx", "ctxmax", "tin", "tout"):
        result[key] = fields.get(key, 0)
    result.update(state=fields.get("state", "ready"), since=fields.get("since") or started)
    result.update(overrides)
    result["title"] = next(iter(result["title"].splitlines()), "")
    return result


def snapshot():
    processes = process_table()
    now = time.time()
    rows = []
    for collect in (claude, codex, copilot):
        try:
            for entry in collect(processes, now):
                rows.append(dict(session=entry, connections=connections(entry["pid"], processes)))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    for key, (_, _, _, touched) in list(tails.items()):
        if time.monotonic() - touched > 30:
            del tails[key]
    return rows


if __name__ == "__main__":
    if not LINUX and sys.platform != "darwin":
        sys.exit("Agent Monitor's SSH collector supports Linux and macOS")
    while True:
        try:
            print(PREFIX + json.dumps(snapshot(), allow_nan=False), flush=True)
            time.sleep(1)
        except BrokenPipeError:
            break
