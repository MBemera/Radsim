# RadSim - AI Coding Agent
# Copyright (c) 2024-2026 Matthew Bright
# Licensed under the MIT License. See LICENSE file for details.

"""CLI entry point for RadSim Agent."""

import argparse
import atexit
import logging
import os
import signal
import sys
import warnings

from .version import get_radsim_version

logger = logging.getLogger(__name__)


# Track Ctrl+C presses for emergency stop
_interrupt_count = 0
_last_interrupt = 0

# Reference to active agent for soft cancel
_active_agent = None
_process_handlers_installed = False
_runtime_warnings_configured = False
_system_trust_store_enabled = False


def set_active_agent(agent):
    """Set the active agent for soft cancel support."""
    global _active_agent
    _active_agent = agent


def _emergency_stop_handler(signum, frame):
    """Handle Ctrl+C with escalating response.

    If agent is processing: soft cancel (set interrupt flag, return to prompt)
    If at prompt: raise KeyboardInterrupt (normal behavior)
    Double Ctrl+C within 2 seconds: HARD KILL
    """
    global _interrupt_count, _last_interrupt
    import time

    current_time = time.time()

    # Reset counter if more than 2 seconds since last interrupt
    if current_time - _last_interrupt > 2:
        _interrupt_count = 0

    _interrupt_count += 1
    _last_interrupt = current_time

    if _interrupt_count >= 2:
        print("\n\n  EMERGENCY STOP - Killing process immediately!")
        os._exit(1)

    # Soft cancel: if agent is actively processing, set interrupt flag
    if _active_agent and _active_agent._is_processing.is_set():
        _active_agent._interrupted.set()
        print("\n\n  warning: Cancelling... (press Ctrl+C again to force kill)")
        return

    # At prompt or no agent: raise KeyboardInterrupt
    print("\n\n  warning: Interrupted. Press Ctrl+C again within 2 seconds to FORCE KILL.")
    raise KeyboardInterrupt


def _cleanup_on_exit():
    """Clean up background processes on exit."""
    modes_module = sys.modules.get("radsim.modes")
    if modes_module is not None:
        try:
            modes_module.stop_caffeinate()
        except Exception:
            logger.debug("Stopping caffeinate at exit failed", exc_info=True)

    telegram_module = sys.modules.get("radsim.telegram")
    if telegram_module is not None:
        try:
            telegram_module.stop_listening()
        except Exception:
            logger.debug("Stopping the Telegram listener at exit failed", exc_info=True)

def configure_runtime_warnings():
    """Apply warning filters only when the CLI runtime starts."""
    global _runtime_warnings_configured
    if _runtime_warnings_configured:
        return

    warnings.filterwarnings(
        "ignore",
        message="Core Pydantic V1 functionality",
        category=UserWarning,
    )
    _runtime_warnings_configured = True


def install_process_handlers():
    """Install signal and exit handlers once per process."""
    global _process_handlers_installed
    if _process_handlers_installed:
        return

    signal.signal(signal.SIGINT, _emergency_stop_handler)
    atexit.register(_cleanup_on_exit)
    _process_handlers_installed = True


def use_system_trust_store():
    """Verify TLS with the OS trust store so OS distrust lists apply.

    Python's ssl module copies Windows roots into OpenSSL but ignores the
    Windows untrusted-certificate list, so distrusted CAs still verify.
    """
    global _system_trust_store_enabled
    if _system_trust_store_enabled:
        return

    import truststore

    truststore.inject_into_ssl()
    _system_trust_store_enabled = True


def parse_arguments():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        prog="radsim",
        description="RadSim - Radically Simple Code Generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  radsim "Create a Python function to validate emails"
  radsim "Build a REST API in Go"
  radsim --yes "Refactor src/utils.js"
  radsim  (starts interactive mode)

Environment variables:
  RADSIM_PROVIDER   Provider (openrouter, openai, claude, chatgpt)
  RADSIM_API_KEY    Your API key
        """,
    )

    parser.add_argument(
        "prompt",
        nargs="?",
        help="The coding task (omit for interactive mode)",
    )

    parser.add_argument(
        "--provider",
        "-p",
        choices=["openrouter", "openai", "claude", "chatgpt"],
        help="Provider; chatgpt uses your subscription through Codex (default: openrouter)",
    )

    parser.add_argument(
        "--api-key",
        "-k",
        help="API key (or use RADSIM_API_KEY env var)",
    )

    parser.add_argument(
        "--model",
        "-m",
        help="Model ID for the selected provider (or use RADSIM_MODEL env var)",
    )

    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Auto-confirm actions without prompting",
    )

    parser.add_argument(
        "--direct",
        "--yolo",
        action="store_true",
        help="Run in Pi-style direct mode (full shell & filesystem access, no prompts — default)",
    )

    parser.add_argument(
        "--safe",
        "--confirm",
        action="store_true",
        help="Run in confirmation-prompted safe mode (CWD-scoped, confirms writes/shell)",
    )

    parser.add_argument(
        "--thinking",
        help="Set thinking/reasoning effort (off, minimal, low, medium, high, xhigh, max)",
    )

    parser.add_argument(
        "--continue",
        "-c",
        dest="continue_session",
        action="store_true",
        help="Continue the most recent saved session for the current directory",
    )

    parser.add_argument(
        "--resume",
        "-r",
        action="store_true",
        help="Pick a saved session to resume",
    )

    parser.add_argument(
        "--session",
        help="Resume a saved session by full/partial ID or file path",
    )

    parser.add_argument(
        "--print",
        dest="print_mode",
        action="store_true",
        help="Non-interactive print mode: process prompt and exit",
    )

    parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help="Start interactive mode even when an initial prompt is given",
    )

    parser.add_argument(
        "--skill",
        action="append",
        default=[],
        help="Load an extra SKILL.md file or skill directory (can be repeated)",
    )

    parser.add_argument(
        "--no-skills",
        "-ns",
        action="store_true",
        help="Disable Agent Skills discovery and loading",
    )

    parser.add_argument(
        "--no-context-files",
        "-nc",
        action="store_true",
        help="Disable AGENTS.md, CLAUDE.md, and RADSIM.md loading",
    )

    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="Use compact Pi-style startup header",
    )

    parser.add_argument(
        "--banner",
        action="store_true",
        help="Show the full animated RadSim startup banner",
    )

    parser.add_argument(
        "--preview-banner",
        action="store_true",
        help="Play the Ghostty TrueColor RadSim logo animation and exit",
    )

    parser.add_argument(
        "--list-models",
        nargs="?",
        const="",
        default=None,
        metavar="SEARCH",
        help="List available models (with optional substring search) and exit",
    )

    parser.add_argument(
        "--verbose",
        "-V",
        action="store_true",
        help="Enable verbose output",
    )

    parser.add_argument(
        "--no-stream",
        action="store_true",
        help="Disable streaming responses",
    )

    parser.add_argument(
        "--context-file",
        help="Load initial context from a file (e.g. context.md)",
    )

    parser.add_argument(
        "--version",
        "-v",
        action="version",
        version=f"RadSim {get_radsim_version()}",
    )

    parser.add_argument(
        "--skip-onboarding",
        action="store_true",
        help="Skip the first-time setup wizard",
    )

    parser.add_argument(
        "--setup",
        action="store_true",
        help="Re-run the setup wizard",
    )

    parser.add_argument(
        "--skip-update-check",
        action="store_true",
        help="Skip the startup update check",
    )

    return parser.parse_args()


def _run_single_shot_mode(config, prompt, context_file, *, session_data=None):
    """Import the agent runtime only when single-shot mode is used."""
    from .agent import run_single_shot
    from .output import print_agent_response

    response = run_single_shot(config, prompt, context_file, session_data=session_data)
    if not config.stream:
        print_agent_response(response)


def _run_interactive_mode(config, context_file, *, session_data=None, initial_prompt=None):
    """Import the agent runtime only when interactive mode is used."""
    from .agent import run_interactive

    run_interactive(
        config,
        context_file,
        session_data=session_data,
        initial_prompt=initial_prompt,
    )


def _persist_explicit_model_selection(args, config):
    """Persist an explicit CLI provider/model choice for future instances."""
    if not args.provider and not args.model:
        return

    from .config import save_last_model_selection

    save_last_model_selection(config.provider, config.model)


def _handle_omarchy_subcommand() -> int | None:
    """Handle `radsim omarchy [status|setup|launcher]`."""
    if len(sys.argv) < 2 or sys.argv[1] != "omarchy":
        return None

    import shutil

    from .agent_config import get_agent_config_manager
    from .omarchy import (
        discover_agent_skills,
        install_omarchy_launcher,
        is_omarchy,
        load_omarchy_colors,
        omarchy_theme_name,
        read_global_agents_md,
    )
    from .theme import (
        load_active_palette_name,
        save_animation_level,
        save_palette_selection,
        save_quiet_startup,
    )

    action = sys.argv[2].lower() if len(sys.argv) >= 3 else "status"

    if action in ("setup", "launcher"):
        desktop_path = install_omarchy_launcher()
        if action == "setup":
            if is_omarchy() and load_omarchy_colors():
                save_palette_selection("omarchy")
            save_quiet_startup(False)
            save_animation_level("full")
            get_agent_config_manager().set_security_level("direct")
            print(
                "  ok RadSim configured for Omarchy "
                "(direct mode, live Omarchy theme, full Ghostty banner animation)"
            )
        print(f"  ok Desktop launcher installed: {desktop_path}")
        return 0

    if action == "status":
        detected = is_omarchy()
        theme = omarchy_theme_name() or "(none)"
        colors = load_omarchy_colors()
        skills = discover_agent_skills()
        has_global_agents = bool(read_global_agents_md())
        print(f"  Omarchy detected:    {'yes' if detected else 'no'}")
        print(f"  Active system theme: {theme} ({'loaded' if colors else 'unavailable'})")
        print(f"  RadSim palette:      {load_active_palette_name()}")
        print(f"  Security level:      {get_agent_config_manager().get('security_level', 'direct')}")
        print(f"  Discovered skills:   {len(skills)}")
        print(f"  Global AGENTS.md:    {'loaded' if has_global_agents else 'empty/none'}")
        print(f"  Wayland clipboard:   {'wl-copy' if shutil.which('wl-copy') else 'unavailable'}")
        print(f"  Linux sandbox:       {'bwrap' if shutil.which('bwrap') else 'unavailable'}")
        print(f"  Sleep inhibit:       {'systemd-inhibit' if shutil.which('systemd-inhibit') else 'unavailable'}")
        return 0

    print("Usage: radsim omarchy [status|setup|launcher]")
    return 1


def _handle_list_models(args) -> int:
    """Print available models for the chosen provider (filtered by optional search)."""
    from .config import PROVIDER_MODELS, resolve_provider

    provider = resolve_provider(args.provider)
    search = (args.list_models or "").strip().lower()
    if provider == "chatgpt":
        from .codex_cli import run_account_command

        return run_account_command("models")

    models = PROVIDER_MODELS.get(provider, [])
    if provider == "openrouter":
        try:
            from .openrouter_models import list_selectable_models

            live = list_selectable_models()
            if live:
                models = [(m["id"], m.get("name") or m["id"]) for m in live]
        except Exception:
            pass

    matched = [
        (mid, label)
        for mid, label in models
        if not search or search in mid.lower() or search in label.lower()
    ]
    print(f"Models for {provider} ({len(matched)}):")
    for mid, label in matched:
        print(f"  {mid:<42} {label}")
    return 0


def _resolve_requested_session(args):
    """Resolve --session, --continue, or --resume into a saved session dict."""
    from .sessions import latest_session_for_cwd, list_sessions, load_session

    if args.session:
        loaded = load_session(args.session)
        if loaded is None:
            print(f"  warning: Session '{args.session}' not found.")
        return loaded
    if args.continue_session:
        loaded = latest_session_for_cwd()
        if loaded is None:
            print("  No previous session found for this directory; starting fresh.")
        return loaded
    if args.resume:
        sessions = list_sessions(limit=15)
        if not sessions:
            print("  No saved sessions found; starting fresh.")
            return None
        from .menu import interactive_menu

        options = [
            (s["id"], f"{s['id']}  {s.get('title', '(untitled)')[:52]}")
            for s in sessions
        ]
        chosen = interactive_menu("RESUME SESSION", options)
        if chosen:
            return load_session(chosen)
    return None


def _handle_login_subcommand() -> int | None:
    """Intercept `radsim login <provider>` / `radsim logout <provider>`.

    Returns an exit code if the subcommand was handled, or None to let the
    normal argparse flow proceed.
    """
    if len(sys.argv) < 2:
        return None
    action = sys.argv[1]
    if action in ("status", "models") and sys.argv[2:3] == ["chatgpt"]:
        from .codex_cli import run_account_command

        if len(sys.argv) != 3:
            raise SystemExit(f"Usage: radsim {action} chatgpt")
        return run_account_command(action)
    if action not in ("login", "logout"):
        return None

    sub_parser = argparse.ArgumentParser(prog=f"radsim {sys.argv[1]}")
    sub_parser.add_argument(
        "provider",
        choices=["openrouter", "openai", "claude", "chatgpt"],
    )
    sub_parser.add_argument(
        "--device-code",
        action="store_true",
        help="ChatGPT login without a local browser callback",
    )

    sub_args = sub_parser.parse_args(sys.argv[2:])
    if sub_args.device_code and (sub_args.provider != "chatgpt" or action != "login"):
        sub_parser.error("--device-code is only valid for login chatgpt")
    if sub_args.provider == "chatgpt":
        from .codex_cli import run_account_command

        return run_account_command(action, device_code=sub_args.device_code)
    from . import login as login_module

    if sys.argv[1] == "login":
        return login_module.run_login(sub_args.provider)
    return login_module.run_logout(sub_args.provider)


def _complete_onboarding(args) -> None:
    """Run the setup wizard and apply its choices to the parsed arguments."""
    from .config import SUBSCRIPTION_PROVIDER
    from .onboarding import run_onboarding

    api_key, provider, _model = run_onboarding()

    if provider == SUBSCRIPTION_PROVIDER:
        from .codex_cli import run_account_command

        if run_account_command("login") != 0:
            sys.exit(1)
        args.provider = provider
        args.api_key = None
        return
    if not api_key:
        sys.exit(0)

    args.provider = provider
    args.api_key = api_key


def main():
    """Main entry point."""
    from .log_config import configure_logging

    use_system_trust_store()
    configure_runtime_warnings()
    install_process_handlers()
    configure_logging()

    omarchy_exit = _handle_omarchy_subcommand()
    if omarchy_exit is not None:
        sys.exit(omarchy_exit)

    login_exit = _handle_login_subcommand()
    if login_exit is not None:
        sys.exit(login_exit)

    args = parse_arguments()

    if args.preview_banner:
        from .agent_config import get_agent_config_manager
        from .config import DEFAULT_MODELS, resolve_provider
        from .omarchy import discover_agent_skills
        from .output import print_boot_sequence

        provider = resolve_provider(args.provider)
        model = args.model or DEFAULT_MODELS.get(provider, "z-ai/glm-5.3")
        print_boot_sequence(
            provider,
            model,
            animated=True,
            reasoning_effort=args.thinking or "medium",
            security_level=get_agent_config_manager().get("security_level", "direct"),
            skill_count=len(discover_agent_skills()),
        )
        sys.exit(0)

    if args.list_models is not None:
        sys.exit(_handle_list_models(args))

    from .access_control import check_access_on_startup
    from .config import load_config
    from .health import check_health, check_secret_expirations
    from .onboarding import should_run_onboarding
    from .output import print_error
    from .tools.sandbox import set_auto_mode

    # T&C is shown only during onboarding (first-time setup), not every login

    # Force re-run setup if --setup flag is passed
    if args.setup:
        _complete_onboarding(args)
    # Normal first-run onboarding (unless skipped)
    elif (
        should_run_onboarding()
        and not args.skip_onboarding
        and not args.api_key
        and not args.provider
    ):
        _complete_onboarding(args)

    # Check access control first (if enabled)
    if not check_access_on_startup():
        sys.exit(1)

    quiet_startup = True if args.quiet else (False if args.banner else None)

    # Load configuration
    try:
        config = load_config(
            provider_override=args.provider,
            api_key_override=args.api_key,
            model_override=args.model,
            auto_confirm=args.yes or args.direct,
            verbose=args.verbose,
            stream=not args.no_stream,
            safe_mode=args.safe,
            reasoning_effort_override=args.thinking,
            quiet_startup=quiet_startup,
            no_skills=args.no_skills,
            no_context_files=args.no_context_files,
            extra_skill_paths=tuple(args.skill or ()),
        )
    except ValueError as error:
        print_error(str(error))
        sys.exit(1)

    set_auto_mode(config.auto_confirm)

    try:
        _persist_explicit_model_selection(args, config)
    except (OSError, ValueError) as error:
        print_error(f"Could not save model preference: {error}")

    # Production Readiness: Run startup health checks
    health_status = check_health(config)
    if not health_status.healthy:
        print_error("Health check failed:")
        for name, info in health_status.checks.items():
            if not info["ok"]:
                print_error(f"  - {name}: {info['message']}")
        sys.exit(1)

    # Check for expiring secrets
    expiration_warnings = check_secret_expirations()
    for warning in expiration_warnings:
        if warning["status"] == "expired":
            print_error(f"WARNING: {warning['message']}")
        else:
            print(f"  Note: {warning['message']}")

    # Check for updates (non-blocking, fail-silent)
    if not args.skip_update_check:
        from .update_checker import check_for_updates, format_update_notice

        try:
            current_ver = get_radsim_version()
            latest_ver = check_for_updates(current_ver)
            if latest_ver:
                print(format_update_notice(latest_ver, current_ver))
        except Exception:
            pass  # Never let update check break startup

    session_data = _resolve_requested_session(args)

    # Run in appropriate mode (CLI)
    if args.prompt and not args.interactive:
        try:
            _run_single_shot_mode(config, args.prompt, args.context_file, session_data=session_data)
        except KeyboardInterrupt:
            print("\nCancelled.")
            sys.exit(130)
        except Exception as error:
            print_error(str(error))
            sys.exit(1)
    else:
        try:
            _run_interactive_mode(
                config,
                args.context_file,
                session_data=session_data,
                initial_prompt=args.prompt if args.interactive else None,
            )
        except KeyboardInterrupt:
            print("\nGoodbye!")
            sys.exit(130)


if __name__ == "__main__":
    main()
