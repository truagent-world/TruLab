from __future__ import annotations

"""Interactive Run commands, local Raft connect, and the watch loop."""

import json
import queue
import shlex
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

from trulab.engine.prompt import message_sender, message_text
from trulab.protocol.errors import RegistryError
from trulab.protocol.runtime_config import RuntimeConfig
from trulab.raft.client import RaftClient, RaftError, urllib_transport
from trulab.runtime.environment import EnvError
from trulab.runtime.secrets import CredentialError, normalize_api_key
from trulab.workflow.events import format_events, persist_clock, tick_events


ENV_PATH = Path.home() / "code/raft-source/.dev-env-trulab.json"


BASE = "http://localhost:13051"


POLL_SECONDS = RuntimeConfig.poll_interval_seconds


def _lsof_path() -> str:
    for candidate in ("/usr/sbin/lsof", "/usr/bin/lsof"):
        if Path(candidate).is_file():
            return candidate
    raise RaftError("lsof not found")


def local_server_generation(port: int = 13051) -> str:
    listed = subprocess.run(
        [_lsof_path(), "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
        capture_output=True,
        text=True,
        check=False,
    )
    pids = sorted({line.strip() for line in listed.stdout.splitlines() if line.strip()})
    if not pids:
        raise RaftError("Local Raft server is not listening")
    stamps = []
    for pid in pids:
        started = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", pid],
            capture_output=True,
            text=True,
            check=False,
        )
        stamp = started.stdout.strip()
        if stamp:
            stamps.append(f"{pid}:{stamp}")
    if not stamps:
        raise RaftError("Cannot read Raft server start time")
    return "|".join(stamps)


def connect(env_path: Path = ENV_PATH, base: str = BASE) -> RaftClient:
    env = json.loads(env_path.read_text(encoding="utf-8"))
    owner = env["accounts"]["owner"]
    # Authentication is deployment-wide; each Run chooses its own server.
    server_id = None

    def transport(method, path, token, body, server_id_header):
        return urllib_transport(method, path, token, body, server_id_header, base=base)

    client = RaftClient(server_id, transport)
    client.login(owner["email"], owner["password"])
    return client


def _loop(
    session,
    stdin=None,
    stdout=None,
    *,
    duration: float | None = None,
    idle_timeout: float | None = None,
    non_interactive: bool = False,
) -> str:
    if duration is not None and duration <= 0:
        raise ValueError("duration must be greater than 0")
    if idle_timeout is not None and idle_timeout <= 0:
        raise ValueError("idle_timeout must be greater than 0")
    reader = sys.stdin if stdin is None else stdin
    writer = sys.stdout if stdout is None else stdout
    headless = duration is not None or idle_timeout is not None or non_interactive
    interactive = not headless and stdin is None and sys.stdin.isatty()
    stop = threading.Event()
    clock = None
    reason = "manual_stop"
    if interactive or headless:
        if interactive:
            writer.write(HELP)
        names = " ".join(str(agent.get("name")) for agent in session.agents)
        if names:
            writer.write("Agents on the server: " + names + "\n")
        else:
            writer.write("No Agents or channels on the server yet. Use create to make a channel, and agent <name> dsh to create an Agent and enter its API key.\n")
        if interactive:
            writer.write("Auto-reply is on by default. New messages from others go straight into each relevant Agent's guided thinking, and it decides whether to reply.\n")
        else:
            if idle_timeout is not None:
                suffix = f" (convergence exit threshold {idle_timeout:.1f}s" + (f", limit {duration:.1f}s" if duration is not None else "") + ")"
            elif duration is not None:
                suffix = f" (planned runtime {duration:.1f}s)"
            else:
                suffix = " (press Ctrl+C to stop)"
            writer.write(f"Entered non-interactive auto-scheduling mode{suffix}.\n")
        admin_note = session.prepare_admin()
        if admin_note:
            writer.write(admin_note + "\n")
        writer.flush()
        events = session.registry.read().get("config", {}).get("events") or []
        if events:
            deadlines = [float(e["trigger"]["seconds"]) for e in events if e["trigger"]["type"] == "at"]
            clock = threading.Thread(target=_watch_events, args=(session, stop, deadlines), daemon=True)
            clock.start()
        threading.Thread(target=_watch, args=(session, writer, stop, interactive), daemon=True).start()
    try:
        if headless:
            try:
                if duration is not None:
                    reason = "duration_limit"
                if idle_timeout is None:
                    stop.wait(timeout=duration)
                else:
                    start_ts = time.monotonic()
                    deadline = (start_ts + duration) if duration is not None else None
                    step_s = min(1.0, max(0.05, idle_timeout / 3.0))
                    idle_since = None
                    converged = False
                    while not stop.is_set():
                        now = time.monotonic()
                        if deadline is not None and now >= deadline:
                            break
                        wait_s = step_s if deadline is None else min(step_s, max(0.0, deadline - now))
                        if stop.wait(timeout=wait_s):
                            break
                        now = time.monotonic()
                        try:
                            quiescent = bool(session.is_quiescent(now=now))
                        except Exception:
                            quiescent = False
                        last_act = float(getattr(session, "_last_activity_at", 0.0) or 0.0)
                        if quiescent and (now - last_act >= 1.0):
                            if idle_since is None:
                                idle_since = now
                            elif now - idle_since >= idle_timeout:
                                converged = True
                                break
                        else:
                            idle_since = None
                    if converged:
                        reason = "converged"
                        try:
                            persist_clock(session)
                        except Exception:
                            pass
                        status_counts = {}
                        try:
                            for task in (session.registry.read().get("tasks") or {}).values():
                                st = str(task.get("status") or "unknown")
                                status_counts[st] = status_counts.get(st, 0) + 1
                        except Exception:
                            pass
                        if getattr(session, "trace", None):
                            session.trace.append({
                                "op": "run_converged",
                                "idle_timeout": idle_timeout,
                                "elapsed_seconds": getattr(session, "_schedule_elapsed", None),
                                "tasks": status_counts,
                            })
                        writer.write(f"Experiment converged and exited cleanly (idle for {idle_timeout:.1f}s; task counts: {status_counts}).\n")
            except KeyboardInterrupt:
                reason = "manual_stop"
                writer.write("\n")
            events_text = format_events(session)
            if events_text:
                writer.write(events_text + "\n")
            writer.flush()
            return reason
        while True:
            if interactive:
                writer.write(session.prompt_text())
                writer.flush()
            try:
                line = reader.readline()
            except KeyboardInterrupt:
                writer.write("\n")
                break
            if line == "":
                break
            result = session.execute(line)
            if result is None:
                break
            if result:
                writer.write(result + "\n")
                writer.flush()
        return reason
    except KeyboardInterrupt:
        reason = "manual_stop"
        raise
    except BaseException:
        reason = "error"
        raise
    finally:
        stop.set()
        if clock:
            clock.join()
        session._halt_agents(reason)


def _watch_events(session, stop, deadlines):
    """Keep a single event executor independent of slow Raft message scans."""
    interval = session.runtime.poll_interval_seconds
    last_error = ""
    while not stop.is_set():
        delay = interval
        try:
            if tick_events(session):
                session._last_activity_at = time.monotonic()
            tick = session._schedule_last_tick
            if tick is not None:
                elapsed = session._schedule_elapsed
                remaining = min((t - elapsed for t in deadlines if t > elapsed), default=interval)
                delay = max(0, tick + min(interval, remaining) - time.monotonic())
            last_error = ""
        except Exception as exc:
            if str(exc) != last_error:
                last_error = str(exc)
                session._note(last_error)
        stop.wait(delay)


def _watch(session, writer, stop: threading.Event, show_prompt: bool = True) -> None:
    last_error = ""
    poll_wait = getattr(getattr(session, "runtime", None), "poll_interval_seconds", POLL_SECONDS)
    while not stop.is_set():
        try:
            session.poll()
        except Exception as exc:
            text = str(exc)
            if text != last_error:
                session._note(text)
                last_error = text
        else:
            last_error = ""
        try:
            first = session._notes.get(timeout=poll_wait)
        except queue.Empty:
            continue
        if stop.is_set():
            break
        lines = [first, *session.drain_notes()]
        if show_prompt:
            with session.lock:
                prompt = session.prompt_text()
            writer.write("\n" + "\n".join(lines) + "\n" + prompt)
        else:
            writer.write("\n".join(lines) + "\n")
        writer.flush()

HELP = """
Run commands:
  group <name>                           Create a role-label Group
  agent <name> dsh                       Create a Run Agent (model keys stay local)
  key <agent>                            Bind/update a local model key for an existing Agent
  create <channel> [group...]            Create a Collaboration Channel bound to one or more Groups
  join <agent> <group> / leave <agent> <group>
  allow <agent> / deny <agent>           Explicit members of the current channel
  channels / groups / agents / who
  use <channel name or ID>
  task create "title" "instruction" (--assignee <Agent> | --eligible <selector>)
  tasks                                  Global Task board
  task schema [agent]                    Show the current Task state machine definition
  task transition <K-ID> <action> <agent>
  task retry <create request ID>         Resume an interrupted create
  send <text> / log / run / auto on|off
  flush <agent> <target-id>              Explicitly send a saved result even if new messages arrived
  env / events
  quit                                  Keep the Run, files, and private Sessions
"""


def execute_command(controller, line):
    if getattr(controller, "observer", None):
        controller.observer.command(line)
    try:
        parts = shlex.split(line)
        if not parts:
            return ""
        cmd, *args = parts
        # Commands that wait for a channel writer must not hold the scheduler lock.
        channel_write = cmd in {"send", "flush"} or parts[:2] == ["task", "transition"]
        with nullcontext() if channel_write else controller.lock:
            if cmd in {"quit", "exit"}:
                return None
            if cmd == "help":
                return HELP
            if cmd == "group" and len(args) == 1:
                return controller.create_group(args[0])
            if cmd == "agent" and len(args) == 2 and args[1] == "dsh":
                key = normalize_api_key(controller._prompt_secret("Model API key (hidden): "))
                return controller.create_agent(args[0], api_key=key)
            if cmd == "key" and len(args) == 1:
                aid = controller._named("agents", args[0])
                controller.bind_key(aid, normalize_api_key(controller._prompt_secret("Model API key (hidden): ")))
                return "Model key bound locally"
            if cmd == "create" and args:
                group_ids = [controller._named("groups", g) for g in args[1:]]
                controller.current = controller.create_channel(args[0], groups=group_ids)
                return f"Current Channel: {controller.current}"
            if cmd in {"agents", "groups", "channels"}:
                return json.dumps(controller.registry.read()[cmd], ensure_ascii=False, indent=2)
            if cmd == "events":
                return format_events(controller)
            if cmd in {"join", "leave"} and len(args) == 2:
                aid, gid = controller._named("agents", args[0]), controller._named("groups", args[1])
                (controller.join_group if cmd == "join" else controller.leave_group)(aid, gid)
                return "Membership synced"
            if cmd == "use" and len(args) == 1:
                try:
                    tid = controller._named("channels", args[0])
                except RegistryError:
                    tid = args[0]
                info, _cid = controller.target(tid)
                controller.current = info["id"]
                return f"Current target: {info['id']} ({info.get('kind') or 'collab'})"
            if cmd == "tasks":
                return controller.board()
            if cmd == "env":
                sandboxes = controller.env.data_root / "sandboxes"
                gateway = None
                try:
                    gateway = controller._ensure_world_loaded()
                except Exception:
                    gateway = getattr(controller, "world", None)
                if gateway is None:
                    summary = "(disabled)"
                else:
                    try:
                        summary = gateway.prompt_summary(controller._actor_for(None, is_system=True)) or "enabled"
                    except Exception:
                        summary = "enabled"
                return f"sandboxes: {sandboxes}\nworld: {summary}"
            if cmd == "task" and args and args[0] == "retry" and len(args) == 2:
                op = controller.registry.read()["operations"][args[1]]
                return str(controller.tasks.create(
                    op["title"],
                    op["instruction"],
                    request_id=args[1],
                    assignee_agent_id=op.get("assignee_agent_id"),
                    eligible=op.get("eligible"),
                    template=op.get("template"),
                    tags=op.get("tags") or (),
                    requester_agent_id=op.get("requester_agent_id"),
                ))
            if cmd == "task" and args and args[0] == "create" and len(args) >= 3:
                title, instruction, rest = args[1], args[2], args[3:]
                assignee = None
                eligible = []
                index = 0
                while index < len(rest):
                    token = rest[index]
                    if token == "--assignee" and index + 1 < len(rest):
                        assignee = controller._named("agents", rest[index + 1])
                        index += 2
                        continue
                    if token == "--eligible" and index + 1 < len(rest):
                        eligible.append(rest[index + 1])
                        index += 2
                        continue
                    if token.startswith("--"):
                        raise RegistryError(f"Unrecognized task create argument: {token}")
                    if assignee is not None or eligible:
                        raise RegistryError("Task cannot specify both assignee and eligible")
                    assignee = controller._named("agents", token)
                    index += 1
                if assignee and eligible:
                    raise RegistryError("Task cannot specify both assignee and eligible")
                if not assignee and not eligible:
                    raise RegistryError("Task must specify assignee or eligible")
                rid = str(uuid4())
                controller._note(f"Task create request: {rid} (on failure, run task retry {rid})")
                return str(controller.tasks.create(
                    title,
                    instruction,
                    request_id=rid,
                    assignee_agent_id=assignee,
                    eligible=eligible or None,
                ))
            if cmd == "auto" and args in (["on"], ["off"]):
                controller.auto_run = args[0] == "on"
                return "Auto-scheduling " + ("enabled" if controller.auto_run else "disabled")
            if cmd == "run":
                controller._spawn_thinkers(force=True)
                return "Checked pending messages; results appear asynchronously"
            if cmd == "flush" and len(args) == 2:
                aid = controller._named("agents", args[0])
                target, _ = controller.target(args[1])
                if target.get("archived"):
                    raise RegistryError("Target is archived and read-only")
                pending = controller.registry.progress(aid, target["id"]).get("pending")
                if not pending:
                    return "No saved result to send"
                controller._deliver(aid, target, pending, continue_anyway=True)
                return "Saved result sent; new messages will still be processed next turn"
            if cmd == "task" and args and args[0] == "schema" and len(args) in {1, 2}:
                state = controller.registry.read()
                actor = controller._actor_for(controller._named("agents", args[1]) if len(args) == 2 else None, state, is_system=(len(args) == 1))
                return json.dumps(controller.tasks.machine(state).schema_for_actor(actor), ensure_ascii=False, indent=2)
            if cmd == "task" and args and args[0] == "transition" and len(args) == 4:
                task_id, action_name, agent_ref = args[1], args[2], args[3]
                return str(controller.transition_task(task_id, controller._named("agents", agent_ref), action_name))
            info, cid = controller.target()
            if cmd in {"allow", "deny"} and args:
                for name in args:
                    controller.set_member(controller._named("agents", name), cid, cmd == "allow")
                return "Channel membership synced"
            if cmd == "who":
                return str(controller.client.agent_members(cid))
            if cmd == "send" and args:
                body = " ".join(args)
                with controller.writable_channel(info):
                    receipt = controller.client.post_message(info["id"], body, random_id=str(uuid4()))
                if getattr(controller, "observer", None):
                    controller.observer.human_message(info, body, receipt)
                return str(receipt["id"])
            if cmd == "log":
                return "\n".join(f"{message_sender(r)}: {message_text(r)}" for r in controller.client.messages(info["id"]))
            return HELP
    except (ValueError, KeyError, CredentialError, RegistryError, RaftError, EnvError) as exc:
        return str(exc)
