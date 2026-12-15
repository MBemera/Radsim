"""Interactive and single-shot runtime helpers for the main agent."""

import logging
import re
from pathlib import Path

from .output import print_agent_response, print_error, print_warning
from .prompts import get_system_prompt
from .rate_limiter import BudgetExceeded, CircuitBreakerOpen, RateLimitExceeded
from .runtime_context import get_runtime_context

logger = logging.getLogger(__name__)

MAX_PENDING_USER_CONTEXT_ITEMS = 32
_AT_FILE_PATTERN = re.compile(r"(?<!\S)@([~/A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*)")
_MAX_MENTION_FILE_BYTES = 50_000


def expand_at_file_mentions(text: str, *, base_dir: Path | None = None) -> tuple[str, list[Path]]:
    """Expand Pi-style `@path/to/file` mentions by attaching existing text file contents.

    Skips non-existent tokens (so `@handle` or decorators are left untouched).
    """
    if not text or "@" not in text:
        return text, []

    root = base_dir or Path.cwd()
    attached: list[Path] = []
    blocks: list[str] = []
    seen: set[Path] = set()

    for match in _AT_FILE_PATTERN.finditer(text):
        raw_path = match.group(1)
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        try:
            data = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        seen.add(resolved)
        attached.append(resolved)
        if len(data) > _MAX_MENTION_FILE_BYTES:
            data = data[:_MAX_MENTION_FILE_BYTES] + "\n... [truncated]"
        blocks.append(f'<file path="{raw_path}">\n{data}\n</file>')

    if not blocks:
        return text, []
    return text + "\n\n" + "\n\n".join(blocks), attached


def _refresh_agent_prompt(agent):
    """Rebuild the agent system prompt honoring active config flags."""
    agent.system_prompt = get_system_prompt(
        agent.config.provider,
        agent.config.model,
        no_skills=getattr(agent.config, "no_skills", False),
        no_context_files=getattr(agent.config, "no_context_files", False),
        extra_skill_paths=getattr(agent.config, "extra_skill_paths", ()),
    )


def _apply_session_data(agent, session_data):
    """Hydrate an agent with saved session messages and ID."""
    from .sessions import generate_session_id

    if session_data and isinstance(session_data, dict):
        agent.session_id = session_data.get("id") or generate_session_id()
        loaded = session_data.get("messages")
        if isinstance(loaded, list):
            agent.messages = list(loaded)
    elif not getattr(agent, "session_id", None):
        agent.session_id = generate_session_id()


def _persist_agent_session(agent):
    """Save the agent's current messages to ~/.radsim/sessions/."""
    from .sessions import save_session

    session_id = getattr(agent, "session_id", None)
    if not session_id or not getattr(agent, "messages", None):
        return
    save_session(
        session_id,
        agent.messages,
        provider=getattr(agent.config, "provider", ""),
        model=getattr(agent.config, "model", ""),
    )


def _compute_context_percent(agent):
    """Return estimated context window fill percentage, or None."""
    try:
        from .config import get_context_limit

        limit = get_context_limit(agent.config.model)
        if not limit:
            return None
        used = agent.usage_stats.get("input_tokens", 0)
        if used <= 0:
            return None
        return min(100.0, (used / limit) * 100.0)
    except Exception:
        return None


def _run_user_shell_command(command, agent):
    """Run a user-typed `!command` and share the output with the agent.

    The user typed the command themselves, so it runs without a
    confirmation prompt — but it still passes the command policy, so
    catastrophic commands stay blocked at every security level. Output
    is queued into the next message so the model can see what happened.
    """
    import subprocess

    from .output import print_error, print_info
    from .tools.command_policy import get_command_policy
    from .tools.shell import user_shell_invocation

    allowed, reason = get_command_policy().is_command_allowed(command)
    if not allowed:
        print_error(reason)
        return

    invocation, use_shell = user_shell_invocation(command)
    try:
        completed = subprocess.run(
            invocation, shell=use_shell, capture_output=True, text=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        print_error("Command timed out after 120s")
        return
    except OSError as error:
        print_error(str(error))
        return

    output = (completed.stdout or "").strip()
    if completed.stderr and completed.stderr.strip():
        output = f"{output}\n{completed.stderr.strip()}" if output else completed.stderr.strip()

    shown_lines = output.splitlines()[:40]
    for line in shown_lines:
        print(f"  {line}")
    hidden_count = len(output.splitlines()) - len(shown_lines)
    if hidden_count > 0:
        print(f"  ... ({hidden_count} more lines)")
    print_info(f"exit {completed.returncode} — output shared with the agent")

    agent._pending_user_context.append(
        f"[User ran shell command: {command}]\n"
        f"[exit code: {completed.returncode}]\n{output[:4000]}"
    )
    overflow = len(agent._pending_user_context) - MAX_PENDING_USER_CONTEXT_ITEMS
    if overflow > 0:
        del agent._pending_user_context[:overflow]


def run_single_shot(config, prompt, context_file=None, *, session_data=None):
    """Run a single-shot command and return the result."""
    from .agent import RadSimAgent
    from .commands import CommandRegistry
    from .extension_loader import get_extension_loader
    from .user_hooks import fire_session_hooks

    agent = RadSimAgent(config, context_file)
    agent.warm_client_async()
    _apply_session_data(agent, session_data)
    registry = CommandRegistry()
    agent.command_registry = registry
    get_extension_loader(registry).load_approved()
    fire_session_hooks("session_start", provider=config.provider, model=config.model)
    try:
        expanded_prompt, _attached = expand_at_file_mentions(prompt)
        response = agent.process_message(expanded_prompt)
        _persist_agent_session(agent)
        return response
    finally:
        fire_session_hooks("session_end", provider=config.provider, model=config.model)


def run_interactive(config, context_file=None, *, session_data=None, initial_prompt=None):
    """Run the interactive conversation loop."""
    from .agent import RadSimAgent
    from .agent_config import get_agent_config_manager
    from .cli import set_active_agent
    from .commands import CommandRegistry, detect_help_intent
    from .keybindings import check_action_hotkey, check_hotkey
    from .memory import load_memory
    from .modes import get_active_modes, toggle_mode
    from .omarchy import discover_agent_skills
    from .output import (
        print_header,
        print_help,
        print_info,
        print_prompt,
        print_status_bar,
        print_success,
    )

    agent = RadSimAgent(config, context_file)
    agent.warm_client_async()
    _apply_session_data(agent, session_data)
    registry = CommandRegistry()
    agent.command_registry = registry
    set_active_agent(agent)

    import atexit

    from .user_hooks import fire_session_hooks

    skill_count = 0
    if not getattr(config, "no_skills", False):
        try:
            skill_count = len(
                discover_agent_skills(extra_paths=list(getattr(config, "extra_skill_paths", ())))
            )
        except Exception:
            skill_count = 0

    security_level = (
        "safe"
        if getattr(config, "safe_mode", False)
        else get_agent_config_manager().get("security_level", "direct")
    )
    print_header(
        config.provider,
        config.model,
        quiet=getattr(config, "quiet_startup", None),
        reasoning_effort=getattr(config, "reasoning_effort", None),
        security_level=security_level,
        skill_count=skill_count,
    )
    if getattr(config, "open_tasks_sidebar", False):
        from .task_sidebar import get_task_sidebar

        opened, msg = get_task_sidebar().open()
        if not opened:
            print_info(msg)
    if session_data:
        print_info(
            f"Resumed session {agent.session_id} ({len(agent.messages)} messages)"
        )

    from .extension_loader import get_extension_loader

    extension_results = get_extension_loader(registry).load_approved()
    for result in extension_results:
        if not result.get("success"):
            print_warning(result.get("error", "Extension could not be loaded"))

    # Fire AFTER the banner so hook output lands where the user is
    # looking, not scrolled above the logo.
    fire_session_hooks("session_start", provider=config.provider, model=config.model)
    # atexit covers every way the loop can end: /exit, Ctrl+C, or a crash.
    atexit.register(fire_session_hooks, "session_end", config.provider, config.model)

    memory_result = load_memory(memory_type="preference")
    user_name = None
    if memory_result["success"] and memory_result.get("data"):
        data = memory_result["data"]
        user_name = data.get("name") or data.get("username") or data.get("user")
        if user_name:
            print_info(f"Welcome back, {user_name}!")

    memory = get_runtime_context().get_memory()

    # agents.md is injected via the system prompt (get_system_prompt),
    # so it is NOT loaded into the message history here — doing both
    # sent the same content twice on every request.

    # Track how many sessions this project has seen (only for projects
    # that already opted into project memory — no directory scattering)
    if memory.project_mem.radsim_dir.exists():
        project_info = memory.project_mem.data.setdefault("project", {})
        project_info["session_count"] = project_info.get("session_count", 0) + 1
        memory.project_mem._save_json(memory.project_mem.json_file, memory.project_mem.data)

    if memory.session_mem.is_expired():
        print_info("Started new session (previous session expired).")
        import datetime

        memory.session_mem.data = {
            "started_at": datetime.datetime.now().isoformat(),
            "last_active": datetime.datetime.now().isoformat(),
            "active_task": "",
            "conversation_summary": "",
        }
        memory.session_mem.update_activity()
    else:
        active_task = memory.session_mem.data.get("active_task")
        if active_task:
            print_info(f"Resumed session. Active Task: {active_task}")
            memory.session_mem.update_activity()

    pending_initial = initial_prompt
    while True:
        if pending_initial is not None:
            user_input = pending_initial
            pending_initial = None
        else:
            try:
                active_modes = get_active_modes()
                user_input = print_prompt(active_modes, registry=registry)
            except (KeyboardInterrupt, EOFError):
                import sys as _sys

                _sb = _sys.modules.get("radsim.task_sidebar")
                if _sb is not None:
                    _sb.notify_if_open("close")
                print("\nGoodbye!")
                break

        if not user_input.strip():
            continue

        stripped_input = user_input.strip()
        if stripped_input.startswith("!") and len(stripped_input) > 1:
            _run_user_shell_command(stripped_input[1:].strip(), agent)
            continue

        action = check_action_hotkey(user_input.strip())
        if action == "show_code":
            from .output import print_all_session_code

            print_all_session_code()
            continue

        hotkey_mode = check_hotkey(user_input.strip())
        if hotkey_mode:
            is_active, message = toggle_mode(hotkey_mode)
            if is_active:
                print_success(f"{message} - teaching in ALL responses enabled")
            else:
                print_success(message)
            _refresh_agent_prompt(agent)
            continue

        if registry.handle_input(user_input, agent):
            _refresh_agent_prompt(agent)
            continue

        help_topic = detect_help_intent(user_input)
        if help_topic:
            print_help(topic=help_topic)
            continue

        try:
            if user_name and len(agent.messages) == 0:
                agent.messages.append(
                    {"role": "user", "content": f"[System: The user's name is {user_name}]"}
                )

            expanded_input, attached_files = expand_at_file_mentions(user_input)
            if attached_files:
                names = ", ".join(p.name for p in attached_files)
                print_info(f"Attached: {names}")

            import sys as _sys

            _sb = _sys.modules.get("radsim.task_sidebar")
            if _sb is not None:
                _sb.notify_if_open("on_turn_start", user_input)
            try:
                with agent._processing_lock:
                    response = agent.process_message(expanded_input)
            finally:
                if _sb is not None:
                    _sb.notify_if_open("on_turn_end")

            _persist_agent_session(agent)

            try:
                get_runtime_context().get_memory().session_mem.update_activity()
            except Exception:
                logger.debug("Session activity update failed", exc_info=True)

            if not config.stream:
                print_agent_response(response)

            print_status_bar(
                agent.config.model,
                agent.usage_stats["input_tokens"],
                agent.usage_stats["output_tokens"],
                usage_limits=getattr(agent.client, "usage_limits", None),
                tokens_per_second=getattr(agent, "_last_tokens_per_second", None),
                context_percent=_compute_context_percent(agent),
                provider=agent.config.provider,
                reasoning_effort=getattr(agent.config, "reasoning_effort", None),
            )

        except RateLimitExceeded as error:
            print_error(f"\nEMERGENCY STOP LOOP PROTECTION: {error}")
            print_warning("The AI was making too many consecutive calls. Try a simpler request.")
        except CircuitBreakerOpen as error:
            print_error(f"\nEMERGENCY STOP ERROR PROTECTION: {error}")
            print_warning("Too many consecutive errors. Please wait before retrying.")
        except BudgetExceeded as error:
            print_error(f"\nEMERGENCY STOP BUDGET PROTECTION: {error}")
            print_warning("Session token limit reached. Start a new session with 'radsim'.")
        except Exception as error:
            print_error(str(error))


TOOL_CATEGORIES = {
    "File Operations": [
        "read_file",
        "read_many_files",
        "write_file",
        "replace_in_file",
        "rename_file",
        "delete_file",
        "multi_edit",
        "batch_replace",
        "apply_patch",
    ],
    "Directory": ["list_directory", "create_directory"],
    "Search": ["glob_files", "grep_search", "search_files"],
    "Code Intelligence": ["find_definition", "find_references", "repo_map", "analyze_code"],
    "Shell & System": ["run_shell_command", "install_system_tool", "run_docker"],
    "Web & Browser": [
        "web_fetch",
        "browser_open",
        "browser_click",
        "browser_type",
        "browser_screenshot",
        "computer",
    ],
    "Git (Read)": ["git_status", "git_diff", "git_log", "git_branch"],
    "Git (Write)": ["git_add", "git_commit", "git_checkout", "git_stash"],
    "Testing & Validation": [
        "run_tests",
        "lint_code",
        "format_code",
        "type_check",
        "generate_tests",
    ],
    "Dependencies & Setup": [
        "list_dependencies",
        "add_dependency",
        "remove_dependency",
        "npm_install",
        "pip_install",
        "init_project",
        "get_project_info",
    ],
    "Task Planning": [
        "plan_task",
        "save_context",
        "load_context",
        "todo_read",
        "todo_write",
    ],
    "Sub-Agents & Scheduling": [
        "delegate_task",
        "submit_completion",
        "schedule_task",
        "list_schedules",
    ],
    "Skills & Memory": [
        "add_skill",
        "remove_skill",
        "list_skills",
        "save_memory",
        "load_memory",
        "forget_memory",
    ],
    "Custom Tools": ["add_tool", "list_custom_tools", "remove_tool"],
    "Integrations": ["send_telegram", "database_query", "deploy", "refactor_code"],
}


def print_tools_list():
    """Print every available tool, grouped by category.

    Category membership is validated against TOOL_DEFINITIONS so removed
    tools disappear automatically and any new tool still shows up (under
    "Other" until it is placed in a category).
    """
    from .tools import TOOL_DEFINITIONS

    available = {tool["name"] for tool in TOOL_DEFINITIONS}

    print(f"\n Available Tools ({len(available)} total):")
    print("-" * 50)

    categorized = set()
    for category, tools in TOOL_CATEGORIES.items():
        existing = [tool for tool in tools if tool in available]
        categorized.update(existing)
        if existing:
            print(f"\n  {category}:")
            for tool in existing:
                print(f"    - {tool}")

    uncategorized = sorted(available - categorized)
    if uncategorized:
        print("\n  Other:")
        for tool in uncategorized:
            print(f"    - {tool}")

    try:
        from .mcp_client import get_mcp_manager

        manager = get_mcp_manager()
        mcp_tools = manager.get_connected_tool_list()
        if mcp_tools:
            tools_by_server = {}
            for tool in mcp_tools:
                tools_by_server.setdefault(tool["server"], []).append(tool)
            for server, server_tools in tools_by_server.items():
                print(f"\n  MCP: {server}:")
                for tool in server_tools:
                    description = f" — {tool['description']}" if tool["description"] else ""
                    print(f"    - {tool['namespaced']}{description}")
    except ImportError:
        pass

    print()
