"""Learning, customization, and integration slash-command handlers."""

from .output import print_block, print_error, print_info, print_labeled_values, print_titled_block
from .runtime_context import get_runtime_context


class LearningCommandHandlersMixin:
    """Handlers for learning, memory, skills, and Telegram commands."""

    def _cmd_good(self, agent):
        """Mark last response as good (positive feedback)."""
        from .learning import record_feedback

        last_response = getattr(agent, "_last_response", "")
        if not last_response:
            print_info("No recent response to rate.")
            return

        record_feedback("good", last_response)
        print_info("Thanks! Recorded positive feedback.")

    def _cmd_improve(self, agent):
        """Mark last response for improvement (negative feedback)."""
        from .learning import record_feedback

        last_response = getattr(agent, "_last_response", "")
        if not last_response:
            print_info("No recent response to rate.")
            return

        record_feedback("improve", last_response)
        print_info("Thanks! Will learn from this to improve.")

    def _cmd_stats(self, agent, args=None):
        """Show learning statistics, or a deeper view via a subaction."""
        views = {
            "report": self._cmd_report,
            "audit": self._cmd_audit,
            "prefs": self._cmd_preferences,
            "preferences": self._cmd_preferences,
            "prompt": self._cmd_prompt_stats,
        }
        if args:
            view = views.get(args[0].lower())
            if view is None:
                print_info("Usage: /stats [report|audit|prefs|prompt]")
                return
            view(agent)
            return

        self._show_learning_summary()

    def _show_learning_summary(self):
        """Show learning statistics summary."""
        from .learning import get_learning_stats

        stats = get_learning_stats()
        summary = stats.get("summary", {})

        rows = (
            ("Tasks Completed:", summary.get("total_tasks_completed", 0)),
            ("Success Rate:", f"{summary.get('overall_task_success_rate', 0):.1%}"),
            ("Errors Tracked:", summary.get("total_errors_tracked", 0)),
            ("Feedback Received:", summary.get("total_feedback_received", 0)),
            ("Examples Stored:", summary.get("total_examples_stored", 0)),
            ("Tools Tracked:", summary.get("total_tools_tracked", 0)),
        )
        print_titled_block(
            "LEARNING STATISTICS",
            [f"  {label:<20}{value}" for label, value in rows],
            footer=("  Use /report for full details, /audit to review preferences.",),
        )

    def _cmd_report(self, agent):
        """Export detailed learning report."""
        from .learning import export_learning_report

        report = export_learning_report(format="text")
        print(report)

    def _cmd_audit(self, agent):
        """Audit learned preferences."""
        from .learning import get_analytics

        analytics = get_analytics()
        audit = analytics.audit_learned_preferences()

        lines = (
            [f"  {key}: {info['current_value']}" for key, info in audit.items()]
            if audit
            else ["  No preferences learned yet."]
        )
        print_titled_block(
            "LEARNED PREFERENCES AUDIT",
            lines,
            footer=("  Use /reset preferences to clear all preferences.",),
        )

    def _cmd_reset(self, agent, args=None):
        """Reset learned data or budget for a category."""
        from .learning import reset_learning_category
        from .menu import interactive_menu

        if not args:
            choice = interactive_menu(
                "RESET",
                [
                    ("budget", "Reset token budget"),
                    ("preferences", "Reset learned code style & preferences"),
                    ("errors", "Reset error patterns"),
                    ("examples", "Reset few-shot examples"),
                    ("tools", "Reset tool effectiveness data"),
                    ("reflections", "Reset task reflections"),
                    ("all", "Reset everything"),
                ],
            )
            if choice is None:
                return
            args = [choice]

        category = args[0].lower()

        if category == "budget":
            if hasattr(agent, "protection"):
                agent.protection.reset_all()
                print_info("ok Token budget reset. Session limits cleared.")
                print_info(f"  Input tokens: 0 / {agent.config.max_session_input_tokens or '∞'}")
                print_info(
                    f"  Output tokens: 0 / {agent.config.max_session_output_tokens or '∞'}"
                )
            else:
                print_info("No budget to reset.")
            return

        if category == "all" and hasattr(agent, "protection"):
            agent.protection.reset_all()
            print_info("ok Token budget reset.")

        result = reset_learning_category(category)

        if result["success"]:
            print_info(result["message"])
        else:
            print_error(result.get("error", "Reset failed"))

    def _cmd_preferences(self, agent):
        """Show learned preferences."""
        from .learning import get_learned_preferences

        prefs = get_learned_preferences()

        style = prefs.get("code_style", {})
        rows = [
            ("Code Indentation:", f"{style.get('indentation', 4)} spaces"),
            ("Naming Convention:", style.get("naming_convention", "snake_case")),
            ("Prefers Comments:", "Yes" if style.get("prefers_comments") else "No"),
            ("Prefers Type Hints:", "Yes" if style.get("prefers_type_hints") else "No"),
            ("Verbosity:", prefs.get("verbosity", "medium")),
        ]
        preferred_tools = prefs.get("preferred_tools", [])
        if preferred_tools:
            rows.append(("Preferred Tools:", ", ".join(preferred_tools[:5])))
        print_titled_block(
            "LEARNED PREFERENCES",
            [f"  {label:<20}{value}" for label, value in rows],
        )

    def _cmd_trust(self, agent, args=None):
        """View or reset learned confirmation trust."""
        from .trust_bandit import get_trust_bandit

        args = args or []
        bandit = get_trust_bandit()

        if not args:
            self._print_trust_stats(agent, bandit)
            return

        command = args[0].lower()
        if command == "reset":
            self._reset_trust_stats(bandit, args)
            return

        if command in ("low", "medium", "high"):
            agent.config.trust_mode = command
            print_info(f"Trust mode set to {command}.")
            return

        print_error("Usage: /trust, /trust reset [tool], /trust low, /trust medium")

    def _print_trust_stats(self, agent, bandit):
        """Print trust-bandit stats."""
        stats = bandit.get_stats()
        mode = getattr(agent.config, "trust_mode", "medium")

        print_block(
            (
                "  Trust bandit",
                f"  Mode: {mode}",
                "  Generated code, extension activation, Tier 2, and unknown tools",
                "  always require confirmation and are excluded from learned trust.",
            )
        )

        if not stats:
            print_info("No trust data yet. Learning starts after 5 confirms per action.")
            return

        for entry in stats:
            signature = entry["signature"]
            if len(signature) > 52:
                signature = signature[:49] + "..."
            print(
                f"  {entry['tool']:<16} {signature:<52} "
                f"trust={entry['trust']:.2f} n={entry['observations']}"
            )
        print()

    def _reset_trust_stats(self, bandit, args):
        """Reset trust data from the /trust command."""
        if len(args) > 1:
            tool_name = args[1]
            bandit.reset(tool_name=tool_name)
            print_info(f"Reset trust for {tool_name}.")
            return

        bandit.reset()
        print_info("Reset all trust.")

    def _confirm_security_off(self, safe_input):
        """Warn about disabling security and require typed confirmation."""
        from .agent_config import SECURITY_OFF_WARNING_LINES

        print()
        for line in SECURITY_OFF_WARNING_LINES:
            print_error(f"  {line}")
        print()
        response = safe_input("  Type 'off' to confirm, anything else to cancel: ")
        return response is not None and response.strip().lower() == "off"

    def _security_settings_menu(self, config_mgr):
        """Pick a security preset by number or customize individual switches."""
        from .menu import interactive_menu

        current = config_mgr.get("security_level", "balanced")
        choice = interactive_menu(
            f"SECURITY (current: {current.upper()})",
            [
                ("restrictive", "Restrictive — read-only command whitelist"),
                ("balanced", "Balanced — prompts for every command (default)"),
                ("permissive", "Permissive — prompts, deploy enabled"),
                ("off", "Off — no prompts (catastrophic still blocked)"),
                ("customize", "Customize individual switches"),
            ],
        )
        if choice is None:
            return
        if choice == "customize":
            self._customize_security_switches(config_mgr)
            return
        self._apply_security_level(config_mgr, choice)

    def _reasoning_effort_label(self, agent):
        """Return the active effort, or why this model has no dial."""
        from .config import get_reasoning_effort_options

        provider = getattr(agent.config, "provider", "")
        model = getattr(agent.config, "model", "")
        if not get_reasoning_effort_options(provider, model):
            return "unsupported by this model"
        return self._active_reasoning_effort(agent)

    def _active_reasoning_effort(self, agent):
        """Return the saved effort mapped onto what the model accepts."""
        from .config import load_reasoning_effort, resolve_reasoning_effort

        return resolve_reasoning_effort(
            getattr(agent.config, "provider", ""),
            getattr(agent.config, "model", ""),
            load_reasoning_effort(),
        )

    def _reasoning_effort_menu(self, agent):
        """Pick a reasoning effort from the levels this model supports."""
        from .config import get_reasoning_effort_options
        from .menu import interactive_menu

        model = getattr(agent.config, "model", "")
        options = get_reasoning_effort_options(getattr(agent.config, "provider", ""), model)
        if not options:
            print_info(f"{model} does not expose a reasoning effort setting.")
            return

        current = self._active_reasoning_effort(agent)
        choice = interactive_menu(
            f"REASONING EFFORT (current: {current})",
            [(option, f"{option}{'  ← current' if option == current else ''}") for option in options],
        )
        if choice is None:
            return
        self._apply_reasoning_effort(agent, choice)

    def _apply_reasoning_effort(self, agent, effort):
        """Persist one supported effort and apply it to the live client."""
        from .api_client import create_client
        from .config import get_reasoning_effort_options, save_reasoning_effort

        provider = getattr(agent.config, "provider", "")
        model = getattr(agent.config, "model", "")
        options = get_reasoning_effort_options(provider, model)
        if not options:
            print_info(f"{model} does not expose a reasoning effort setting.")
            return

        effort = str(effort).strip().lower()
        if effort not in options:
            print_info(f"Unsupported reasoning effort: {effort}")
            print_info(f"{model} supports: {', '.join(options)}")
            return

        from .codex_transport import CodexError

        try:
            client = create_client(provider, agent.config.api_key, model, reasoning_effort=effort)
        except CodexError as error:
            print_info(str(error))
            return
        save_reasoning_effort(effort)
        agent.config.reasoning_effort = effort
        agent.client = client
        print_block((f"  Reasoning effort: {effort}", "  Saved to ~/.radsim/settings.json"))

    def _apply_security_level(self, config_mgr, level):
        """Validate a preset choice, gate "off" behind a warning, and apply."""
        from .agent_config import SECURITY_LEVEL_NUMBERS
        from .menu import safe_input

        level = str(level).strip().lower()
        level = SECURITY_LEVEL_NUMBERS.get(level, level)
        if level == "off" and not self._confirm_security_off(safe_input):
            print_info("Security level unchanged.")
            return

        result = config_mgr.set_security_level(level)
        if not result["success"]:
            print_info(f"Error: {result['error']}")
            print_info(f"Valid levels: 1-4 or {', '.join(result.get('valid_levels', []))}")
            return

        lines = [
            f"  Security level set to: {level.upper()}",
            f"  Shell mode: {result['shell_mode']}",
            "  Tool changes:",
        ]
        for tool, enabled in result["tools"].items():
            status = "ON" if enabled else "OFF"
            lines.append(f"    {tool:<16} {status}")
        if level == "off":
            lines.extend(("", "  Destructive commands now run without confirmation."))
            lines.append("  Restore with: /settings security_level balanced")
        print_block(lines)

    def _customize_security_switches(self, config_mgr):
        """Toggle individual security switches and persist the result."""
        from .agent_config import SECURITY_OFF_WARNING_LINES
        from .menu import toggle_menu

        switches = config_mgr.get_security_switches()
        footer = ("Catastrophic commands (rm -rf /, mkfs) stay blocked regardless.",)
        states = toggle_menu("SECURITY SWITCHES", switches, footer_lines=footer)
        if states is None:
            print_info("No changes saved.")
            return

        changed = config_mgr.apply_security_switches(states)
        if not changed:
            print_info("No changes.")
            return

        lines = ["  Saved. Changed switches:"]
        lines.extend(f"    {key:<28} {'ON' if states[key] else 'OFF'}" for key in changed)
        print_block(lines, blank_after=False)
        if not config_mgr.destructive_confirmation_enabled():
            print()
            for line in SECURITY_OFF_WARNING_LINES:
                print_error(f"  {line}")
        print()

    def _read_switch_argument(self, args):
        """Turn on/off style arguments into a bool, or None when not given."""
        if not args:
            return None
        value = str(args[0]).strip().lower()
        if value in ("on", "true", "yes", "enable", "enabled"):
            return True
        if value in ("off", "false", "no", "disable", "disabled"):
            return False
        return None

    def _choose_switch_state(self, title, current):
        """Ask for a new on/off state, showing which one is active now."""
        from .menu import interactive_menu

        marker = " (current)"
        choice = interactive_menu(
            title,
            [
                ("on", f"On{marker if current else ''}"),
                ("off", f"Off{marker if not current else ''}"),
            ],
        )
        if choice is None:
            return None
        return choice == "on"

    def _cmd_auto(self, agent, args=None):
        """Turn auto mode on or off for the rest of this session."""
        from .tools.sandbox import set_auto_mode

        current = bool(agent.config.auto_confirm)
        wanted = self._read_switch_argument(args)
        if wanted is None:
            title = f"AUTO MODE (current: {'ON' if current else 'OFF'})"
            wanted = self._choose_switch_state(title, current)
        if wanted is None:
            print_info("Auto mode unchanged.")
            return

        agent.config.auto_confirm = wanted
        set_auto_mode(wanted)
        lines = [f"  Auto mode: {'ON' if wanted else 'OFF'}"]
        if wanted:
            lines.append("  Routine commands run without prompting; unsafe ones are refused.")
        else:
            lines.append("  Every shell command asks for confirmation again.")
        lines.append(f"  Sandbox: {self._sandbox_state_label(agent)}")
        print_block(lines)

    def _sandbox_state_label(self, agent):
        """Describe whether the sandbox is actually confining commands right now."""
        from .agent_config import get_agent_config_manager
        from .tools.sandbox import sandbox_available

        if not get_agent_config_manager().get("sandbox.auto_mode", False):
            return "off (disabled in settings)"
        if not sandbox_available():
            return "off (needs macOS sandbox-exec or Linux bwrap)"
        if not agent.config.auto_confirm:
            return "idle (applies in auto mode)"
        return "active"

    def _cmd_sandbox(self, agent, args=None):
        """Turn the auto-mode sandbox on or off."""
        from .agent_config import get_agent_config_manager

        config_mgr = get_agent_config_manager()
        current = bool(config_mgr.get("sandbox.auto_mode", False))
        wanted = self._read_switch_argument(args)
        if wanted is None:
            title = f"SANDBOX (current: {'ON' if current else 'OFF'})"
            wanted = self._choose_switch_state(title, current)
        if wanted is None:
            print_info("Sandbox unchanged.")
            return

        config_mgr.set("sandbox.auto_mode", wanted)
        lines = [
            f"  Sandbox setting: {'ON' if wanted else 'OFF'}",
            f"  Right now: {self._sandbox_state_label(agent)}",
        ]
        if wanted:
            lines.append("  Auto-mode writes are confined to the project, temp and caches.")
        else:
            lines.append("  Auto-mode commands can write anywhere you can.")
        print_block(lines)

    def _cmd_settings(self, agent, args=None):
        """View or change agent settings."""
        from .agent_config import get_agent_config_manager
        from .menu import interactive_menu, safe_input

        config_mgr = get_agent_config_manager()

        if not args:
            choice = interactive_menu(
                "SETTINGS",
                [
                    ("view", "View all settings"),
                    ("change", "Change a setting"),
                    ("security", "Set security level"),
                    ("reasoning", f"Reasoning effort [{self._reasoning_effort_label(agent)}]"),
                ],
            )
            if choice is None:
                return

            if choice == "view":
                print(config_mgr.get_config_display())
                return
            if choice == "reasoning":
                self._reasoning_effort_menu(agent)
                return
            if choice == "change":
                key = safe_input("  Setting key: ")
                if key is None:
                    return
                value = safe_input("  New value: ")
                if value is None:
                    return
                args = [key, value]
            elif choice == "security":
                self._security_settings_menu(config_mgr)
                return

        key_path = args[0]

        if key_path == "security" and len(args) == 1:
            self._security_settings_menu(config_mgr)
            return

        if key_path == "security_level" and len(args) >= 2:
            self._apply_security_level(config_mgr, args[1])
            return

        if key_path in ("reasoning", "reasoning_effort"):
            if len(args) == 1:
                self._reasoning_effort_menu(agent)
            else:
                self._apply_reasoning_effort(agent, args[1])
            return

        if len(args) < 2:
            value = config_mgr.get(key_path)
            if value is not None:
                print_block((f"  {key_path} = {value}",))
            else:
                print_info(f"Setting not found: {key_path}")
            return

        raw_value = args[1].lower()
        if raw_value in ("true", "on", "yes"):
            value = True
        elif raw_value in ("false", "off", "no"):
            value = False
        elif raw_value.isdigit():
            value = int(raw_value)
        else:
            value = args[1]

        old_value = config_mgr.get(key_path)
        config_mgr.set(key_path, value)
        print_block((f"  {key_path}: {old_value} -> {value}",))

    def _cmd_evolve(self, agent, args=None):
        """Control learning, proposals, and explicitly approved extensions."""
        from .agent_config import get_agent_config_manager
        from .learning import get_self_improver
        from .menu import interactive_menu

        config_mgr = get_agent_config_manager()
        improver = get_self_improver()
        args = list(args or [])

        if not args:
            proposal_on = bool(config_mgr.get("self_improvement.enabled", False))
            auto_on = bool(config_mgr.get("self_improvement.auto_propose", True))
            learning_on = bool(config_mgr.get("learning.enabled", True))
            extensions_on = bool(config_mgr.get("tools.self_extension", False))
            choice = interactive_menu(
                "EVOLVE",
                [
                    ("status", "Status"),
                    (
                        "off" if proposal_on else "on",
                        f"Proposal engine [{self._on_off(proposal_on)}]",
                    ),
                    (
                        "auto off" if auto_on else "auto on",
                        f"Automatic proposals [{self._on_off(auto_on)}]",
                    ),
                    (
                        "learning off" if learning_on else "learning on",
                        f"Learning collection [{self._on_off(learning_on)}]",
                    ),
                    ("settings", "Configure learning modules"),
                    (
                        "extensions off" if extensions_on else "extensions on",
                        f"Self-extension [{self._on_off(extensions_on)}]",
                    ),
                    ("analyze", "Analyse verified learning data"),
                    ("review", f"Review pending proposals [{len(improver.get_pending_proposals())}]"),
                    ("history", "View proposal history"),
                    ("stats", "View learning and proposal statistics"),
                    ("exit", "Exit"),
                ],
            )
            if choice in (None, "exit"):
                return
            args = choice.split()

        action = args[0].lower()
        if action == "status":
            self._show_evolve_status(config_mgr, improver)
            return

        if action in ("on", "off"):
            enabled = action == "on"
            config_mgr.set("self_improvement.enabled", enabled)
            state = self._on_off(enabled)
            print_info(f"Proposal engine: {state}.")
            if not enabled:
                print_info("Learning data, proposals, automatic preference, and extensions were retained.")
            return

        if action in ("auto", "learning"):
            if len(args) != 2 or args[1].lower() not in ("on", "off"):
                print_info(f"Usage: /evolve {action} on|off")
                return
            enabled = args[1].lower() == "on"
            key = (
                "self_improvement.auto_propose"
                if action == "auto"
                else "learning.enabled"
            )
            config_mgr.set(key, enabled)
            label = "Automatic proposals" if action == "auto" else "Learning collection"
            print_info(f"{label}: {self._on_off(enabled)}.")
            return

        if action == "extensions":
            self._handle_evolve_extensions(agent, config_mgr, args[1:])
            return

        if action == "settings":
            self._configure_evolve_settings(config_mgr)
            return

        if action not in ("analyze", "review", "history", "stats"):
            print_info(
                "Usage: /evolve [status|on|off|auto on|off|learning on|off|"
                "extensions on|off|settings|analyze|review|history|stats]"
            )
            return

        if action == "analyze":
            if not config_mgr.get("self_improvement.enabled", False):
                print_info("Proposal engine is OFF. Enable it with: /evolve on")
                return
            print_block(("  Analyzing learning data...",), blank_after=False)
            new_proposals = improver.analyze_and_propose()
            if new_proposals:
                lines = [f"  Generated {len(new_proposals)} new proposal(s)."]
                lines.extend(f"    - {proposal['title']}" for proposal in new_proposals)
            else:
                lines = ["  No new proposals at this time."]
            print_block(lines, blank_before=False)
            return

        if action == "history":
            history = improver.get_history(limit=15)
            if not history:
                history_lines = ["  No resolved proposals yet."]
            else:
                history_lines = []
                for proposal in history:
                    status_icon = {"approved": "+", "rejected": "-", "skipped": "~"}.get(
                        proposal["status"], "?"
                    )
                    resolved = proposal.get("resolved_at", "")[:10]
                    history_lines.extend(
                        (
                            f"  [{status_icon}] {proposal['title']}",
                            f"      {proposal['status'].upper()} on {resolved}",
                        )
                    )
            print_block(("  === IMPROVEMENT HISTORY ===", "", *history_lines))
            return

        if action == "stats":
            from .learning import get_learning_stats
            from .learning.retrieval import (
                CATEGORY_WEIGHT,
                CONTEXT_WEIGHT,
                DECISION_WEIGHT,
                OUTCOME_WEIGHT,
                RECENCY_WEIGHT,
                REVERT_WEIGHT,
                TEXT_WEIGHT,
            )

            stats = improver.get_stats()
            learning_stats = get_learning_stats()
            summary = learning_stats.get("summary", {})
            stat_lines = [
                "  === SELF-IMPROVEMENT STATS ===",
                "",
                f"  Canonical Events: {learning_stats.get('store', {}).get('event_count', 0)}",
                f"  Verified Success: {summary.get('overall_task_success_rate', 0):.0%}",
                f"  Total Proposals:  {stats['total_proposals']}",
                f"  Pending:          {stats['pending_count']}",
                f"  Approved:         {stats['approved_count']}",
                f"  Rejected:         {stats['rejected_count']}",
                f"  Skipped:          {stats['skipped_count']}",
                f"  Approval Rate:    {stats['approval_rate']:.0%}",
                f"  Last Analysis:    {stats.get('last_analysis_duration_ms', 0):.1f} ms",
                "",
                "  Retrieval Weights:",
                f"    text={TEXT_WEIGHT:.2f} outcome={OUTCOME_WEIGHT:.2f} "
                f"recency={RECENCY_WEIGHT:.2f}",
                f"    decision={DECISION_WEIGHT:.2f} category={CATEGORY_WEIGHT:.2f} "
                f"tool/error={CONTEXT_WEIGHT:.2f} revert={REVERT_WEIGHT:.2f}",
            ]
            if stats["by_type"]:
                stat_lines.extend(("", "  By Type:"))
                stat_lines.extend(
                    f"    {proposal_type:<20} {count}"
                    for proposal_type, count in stats["by_type"].items()
                )
            print_block(stat_lines)
            return

        if not config_mgr.get("self_improvement.enabled", False):
            print_info("Proposal engine is OFF. Enable it with: /evolve on")
            return

        self._review_evolve_proposals(agent, improver)

    @staticmethod
    def _on_off(value):
        return "ON" if value else "OFF"

    def _show_evolve_status(self, config_mgr, improver):
        """Show every evolution-related state without changing it."""
        stats = improver.get_stats()
        learning_modules = config_mgr.get("learning", {})
        active_modules = [
            key
            for key, enabled in learning_modules.items()
            if key != "enabled" and enabled
        ]
        try:
            from .extension_loader import get_extension_loader

            extensions = get_extension_loader().status()
        except Exception:
            extensions = []
        global_count = sum(item.get("scope") == "global" for item in extensions)
        project_count = sum(item.get("scope") == "project" for item in extensions)
        loaded_count = sum(item.get("status") == "loaded" for item in extensions)
        last_analysis = stats.get("last_analysis") or "Never"
        lines = (
            f"  Proposal engine:     {self._on_off(config_mgr.get('self_improvement.enabled', False))}",
            f"  Automatic proposals: {self._on_off(config_mgr.get('self_improvement.auto_propose', True))}",
            f"  Learning collection: {self._on_off(config_mgr.get('learning.enabled', True))}",
            f"  Learning modules:    {len(active_modules)} enabled",
            f"  Self-extension:      {self._on_off(config_mgr.get('tools.self_extension', False))}",
            f"  Extensions found:    {global_count} global, {project_count} project",
            f"  Extensions loaded:   {loaded_count}",
            f"  Pending proposals:   {stats.get('pending_count', 0)}",
            f"  Last analysis:       {last_analysis}",
        )
        print_titled_block("EVOLVE STATUS", lines)

    def _configure_evolve_settings(self, config_mgr):
        """Configure existing evolution keys through one toggle menu."""
        from .menu import toggle_menu

        items = [
            {
                "key": "self_improvement.enabled",
                "label": "Proposal engine",
                "value": config_mgr.get("self_improvement.enabled", False),
            },
            {
                "key": "self_improvement.auto_propose",
                "label": "Automatic proposals",
                "value": config_mgr.get("self_improvement.auto_propose", True),
            },
            {
                "key": "learning.enabled",
                "label": "Learning collection",
                "value": config_mgr.get("learning.enabled", True),
            },
        ]
        for module_name, enabled in sorted(config_mgr.get("learning", {}).items()):
            if module_name == "enabled":
                continue
            items.append(
                {
                    "key": f"learning.{module_name}",
                    "label": module_name.replace("_", " ").title(),
                    "value": enabled,
                }
            )
        states = toggle_menu(
            "EVOLVE SETTINGS",
            items,
            footer_lines=("Self-extension is controlled separately by /evolve extensions.",),
        )
        if states is None:
            print_info("No changes saved.")
            return
        changed = []
        for key, value in states.items():
            value = bool(value)
            if bool(config_mgr.get(key)) != value:
                config_mgr.set(key, value)
                changed.append(key)
        print_info(
            f"Saved {len(changed)} evolve setting change(s)."
            if changed
            else "No changes."
        )

    def _handle_evolve_extensions(self, agent, config_mgr, args):
        """Control the extension capability and loader lifecycle."""
        if not args:
            print_info(
                "Usage: /evolve extensions "
                "on|off|list|approve|trust-project|load|reload|unload|rollback"
            )
            return
        action = args[0].lower()
        if action == "on":
            if config_mgr.get("tools.self_extension", False):
                print_info("Self-extension is already ON.")
                return
            from .menu import safe_input

            print_error("Generated Python extensions can execute locally with your user permissions.")
            confirmation = safe_input("  Type 'enable' to allow reviewed extensions: ")
            if confirmation is None or confirmation.strip().lower() != "enable":
                print_info("Self-extension remains OFF.")
                return
            config_mgr.set("tools.self_extension", True)
            from .extension_loader import get_extension_loader

            get_extension_loader(getattr(agent, "command_registry", None)).load_approved()
            print_info("Self-extension: ON. Generated code still requires explicit approval.")
            return
        if action == "off":
            config_mgr.set("tools.self_extension", False)
            print_info("Self-extension: OFF. Installed files and approvals were retained.")
            return
        if action == "list":
            from .extension_loader import get_extension_loader

            records = get_extension_loader(getattr(agent, "command_registry", None)).status()
            if not records:
                print_info("No extensions discovered.")
                return
            print_titled_block(
                "EXTENSIONS",
                [
                    f"  {item['id']:<28} {item['scope']:<8} {item['status']}"
                    for item in records
                ],
            )
            return
        if action == "trust-project":
            from .menu import safe_input

            print_error(
                "Project extensions are executable Python controlled by this project."
            )
            confirmation = safe_input("  Type 'trust-project' to approve current versions: ")
            if confirmation != "trust-project":
                print_info("Project extensions remain untrusted.")
                return
            from .extension_loader import get_extension_loader

            loader = get_extension_loader(getattr(agent, "command_registry", None))
            result = loader.trust_project()
            loader.load_approved()
            print_info(result["message"])
            return
        if action in ("approve", "load", "reload", "unload", "rollback"):
            if len(args) != 2:
                print_info(f"Usage: /evolve extensions {action} <extension-id>")
                return
            if action == "approve":
                from .menu import safe_input

                print_error(
                    "Approval imports executable Python when the extension is loaded, "
                    "and approved extensions load automatically at the start of every "
                    "later session, including non-interactive runs."
                )
                confirmation = safe_input(
                    f"  Type '{args[1]}' to approve this exact version: "
                )
                if confirmation != args[1]:
                    print_info("Extension was not approved.")
                    return
            from .extension_loader import get_extension_loader

            loader = get_extension_loader(getattr(agent, "command_registry", None))
            result = getattr(loader, action)(args[1])
            if result.get("success"):
                print_info(result.get("message", f"Extension {action} complete."))
            else:
                print_error(result.get("error", f"Extension {action} failed."))
            return
        print_info(
            "Usage: /evolve extensions "
            "on|off|list|approve|trust-project|load|reload|unload|rollback"
        )

    def _review_evolve_proposals(self, agent, improver):
        """Review pending proposals, with a stronger generated-code gate."""
        pending = improver.get_pending_proposals()
        if not pending:
            print_block(
                (
                    "  No pending proposals.",
                    "  Use '/evolve analyze' to generate new proposals from learning data.",
                )
            )
            return

        print_block((f"  === {len(pending)} PENDING PROPOSAL(S) ===",))

        for index, proposal in enumerate(pending, 1):
            lines = [
                f"  [{index}] {proposal['title']}",
                f"      Type: {proposal['proposal_type']}",
                f"      {proposal['description']}",
                f"      Reason: {proposal['reason']}",
            ]
            if proposal.get("proposal_type") == "extension_proposal":
                lines.extend(self._extension_proposal_details(proposal, improver))
            print_block(lines, blank_before=False)

            while True:
                try:
                    choice = input("      [a]pprove / [r]eject / [s]kip / [q]uit? ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print()
                    return

                if choice in ("a", "approve"):
                    allow_generated = False
                    if proposal.get("proposal_type") == "extension_proposal":
                        from .menu import safe_input

                        print_error(
                            "This activates generated Python after validation. "
                            "It can execute locally."
                        )
                        print_error(
                            "It installs globally and loads automatically in every "
                            "later session, including non-interactive runs, until "
                            "you unload it or turn extensions off."
                        )
                        confirmation = safe_input(
                            "      Type 'activate' to approve generated code: "
                        )
                        allow_generated = (
                            confirmation is not None
                            and confirmation.strip().lower() == "activate"
                        )
                        if not allow_generated:
                            print("      Approval cancelled.")
                            break
                    result = improver.approve_proposal(
                        proposal["proposal_id"],
                        allow_generated_code=allow_generated,
                        command_registry=getattr(agent, "command_registry", None),
                    )
                    if result["success"]:
                        print(f"      Applied: {result['message']}")
                    else:
                        print(f"      Failed: {result['error']}")
                    break
                if choice in ("r", "reject"):
                    improver.reject_proposal(proposal["proposal_id"])
                    print("      Rejected.")
                    break
                if choice in ("s", "skip"):
                    improver.skip_proposal(proposal["proposal_id"])
                    print("      Skipped.")
                    break
                if choice in ("q", "quit"):
                    print("      Review paused.")
                    print()
                    return
                print("      Please enter a, r, s, or q.")

            print()

        print_block(("  All proposals reviewed.",), blank_before=False)

    @staticmethod
    def _extension_proposal_details(proposal, improver):
        """Show bounded permissions, files, and source diff without importing code."""
        import difflib
        from pathlib import Path

        action = proposal.get("action", {})
        permissions = action.get("permissions", [])
        lines = [f"      Permissions: {', '.join(permissions) or 'none'}"]
        staging = Path(str(action.get("staging_dir", "")))
        try:
            staging = staging.resolve()
            if improver.staging_root.resolve() not in staging.parents:
                return [*lines, "      Files: unavailable (invalid staging path)"]
            files = sorted(
                str(path.relative_to(staging))
                for path in staging.rglob("*")
                if path.is_file()
            )
            lines.append(f"      Files: {', '.join(files) or 'none'}")
            new_source = (staging / "extension.py").read_text().splitlines()
            extension_id = str(action.get("extension_id", ""))
            active_source = (
                Path.home() / ".radsim" / "extensions" / extension_id / "extension.py"
            )
            old_source = (
                active_source.read_text().splitlines()
                if active_source.is_file()
                else []
            )
            diff = list(
                difflib.unified_diff(
                    old_source,
                    new_source,
                    fromfile="active/extension.py",
                    tofile="staged/extension.py",
                    lineterm="",
                )
            )
            lines.append("      Diff:")
            lines.extend(f"        {line[:160]}" for line in diff[:20])
            if len(diff) > 20:
                lines.append(f"        ... {len(diff) - 20} more line(s)")
        except (OSError, ValueError):
            lines.append("      Files/diff: unavailable")
        return lines

    def _cmd_skill(self, agent, args=None):
        """Configure custom skills/instructions."""
        if not args:
            args = self._prompt_skill_action()
            if args is None:
                return

        action = args[0].lower()
        handlers = {
            "add": self._skill_add,
            "list": self._skill_list,
            "remove": self._skill_remove,
            "templates": self._skill_templates,
            "learn": self._skill_learn,
            "clear": self._skill_clear,
        }
        handler = handlers.get(action)
        if handler is None:
            print_error(f"Unknown action: {action}")
            print_info("Use /skill for help")
            return
        handler(args[1:])

    def _prompt_skill_action(self):
        """Show the skills menu and return the equivalent command args."""
        from .menu import interactive_menu, safe_input
        from .skills import list_skills

        choice = interactive_menu(
            "SKILLS",
            [
                ("add", "Add a custom instruction"),
                ("list", "List active skills"),
                ("remove", "Remove a skill"),
                ("templates", "Show skill templates"),
                ("learn", "Learn skills from a file"),
                ("clear", "Remove all skills"),
            ],
        )
        if choice is None:
            return None

        if choice == "add":
            instruction = safe_input("  Instruction: ")
            return None if instruction is None else ["add", instruction]

        if choice == "remove":
            skills = list_skills()
            if not skills:
                message = "  No skills configured. Add one with /skill add <instruction>"
                print_block((message,), blank_before=False)
                return None
            skill_lines = []
            for index, skill in enumerate(skills, 1):
                preview = skill["instruction"][:60]
                if len(skill["instruction"]) > 60:
                    preview += "..."
                skill_lines.append(f"    {index}. {preview}")
            print_block(skill_lines)
            number = safe_input("  Skill number to remove: ")
            return None if number is None else ["remove", number]

        if choice == "learn":
            path = safe_input("  File path: ")
            return None if path is None else ["learn", path]

        return [choice]

    def _skill_add(self, args):
        """Add one custom instruction."""
        from .skills import add_skill

        if not args:
            print_info("Usage: /skill add <your instruction>")
            print_info("Example: /skill add Always use TypeScript instead of JavaScript")
            return

        instruction = " ".join(args)
        result = add_skill(instruction)
        if result["success"]:
            print_info(f"ok Skill added: {instruction[:50]}...")
            print_info("This will be included in future conversations.")
        else:
            print_error(result.get("error", "Failed to add skill"))

    def _skill_list(self, args):
        """Print all active custom skills and discovered SKILL.md files."""
        from .omarchy import discover_agent_skills
        from .skills import list_skills

        skills = list_skills()
        discovered = discover_agent_skills()
        lines = []
        if skills:
            lines.append("  Custom Instructions (~/.radsim/skills.json):")
            for index, skill in enumerate(skills, 1):
                lines.append(f"    {index}. {skill['instruction']}")
                if skill.get("category"):
                    lines.append(f"       Category: {skill['category']}")
        if discovered:
            if lines:
                lines.append("")
            lines.append("  Discovered Agent Skills (SKILL.md):")
            for skill in discovered:
                lines.append(f"    • {skill.name} [{skill.source}] — {skill.path}")
        if not lines:
            lines = ["  No skills configured."]
            footer = ()
        else:
            footer = (
                f"  Total: {len(skills)} custom instruction(s), {len(discovered)} discovered SKILL.md",
            )
        print_titled_block("ACTIVE SKILLS", lines, footer=footer)

    def _skill_remove(self, args):
        """Remove one skill, offering a picker when no number is given."""
        from .menu import interactive_menu
        from .skills import list_skills, remove_skill

        if args:
            try:
                index = int(args[0]) - 1
            except ValueError:
                print_error("Please provide a valid number")
                return
        else:
            skills = list_skills()
            if not skills:
                print_info("No skills configured. Use /skill add to create one.")
                return
            choice = interactive_menu(
                "REMOVE WHICH SKILL?",
                [
                    (str(number), skill["instruction"][:60])
                    for number, skill in enumerate(skills, 1)
                ],
            )
            if choice is None:
                return
            index = int(choice) - 1

        result = remove_skill(index)
        if result["success"]:
            print_info(f"ok Removed skill: {result.get('removed', '')[:50]}...")
        else:
            print_error(result.get("error", "Failed to remove skill"))

    def _skill_templates(self, args):
        """Print example instructions users can copy."""
        templates = [
            ("Code Style", "Always use 2-space indentation and single quotes"),
            ("Language", "Prefer TypeScript over JavaScript"),
            ("Framework", "Use React with functional components and hooks"),
            ("Testing", "Always include unit tests with pytest"),
            ("Comments", "Add docstrings to all functions"),
            ("Error Handling", "Use try/except with specific exception types"),
            ("Naming", "Use snake_case for Python, camelCase for JavaScript"),
            ("Brevity", "Keep responses concise, skip explanations unless asked"),
        ]
        lines = ["  Copy and modify these examples:", ""]
        for index, (name, example) in enumerate(templates):
            lines.extend((f"  {name}:", f"    /skill add {example}"))
            if index < len(templates) - 1:
                lines.append("")
        print_titled_block("SKILL TEMPLATES", lines)

    def _skill_learn(self, args):
        """Extract skills from a markdown file and review them one by one."""
        from .skills import learn_skills_from_file

        if not args:
            print_info("Usage: /skill learn <path-to-markdown-file>")
            print_info("Example: /skill learn coding-standards.md")
            return

        file_path = " ".join(args)
        print_info(f"Reading skills from: {file_path}")

        result = learn_skills_from_file(file_path)
        if not result["success"]:
            print_error(result.get("error", "Failed to read file"))
            return

        skills_found = result.get("skills", [])
        duplicates = result.get("duplicates_skipped", 0)

        if not skills_found:
            print_info("No new actionable skills found in this file.")
            if duplicates > 0:
                print_info(f"  ({duplicates} skill(s) already exist)")
            return

        print()
        print(f"  Found {len(skills_found)} new skill(s)")
        if duplicates > 0:
            print_info(f"  ({duplicates} duplicate(s) skipped)")
        print()

        saved_count = self._review_learned_skills(skills_found)

        print()
        print_info(f"  Done! Saved {saved_count} new skill(s).")
        if saved_count > 0:
            print_info("  Skills will apply to all future conversations.")
        print()

    def _review_learned_skills(self, skills_found):
        """Ask the user about each extracted skill and save approved ones."""
        from .skills import confirm_and_save_skill

        saved_count = 0
        for index, instruction in enumerate(skills_found, 1):
            print(f"  {index}. {instruction}")
            try:
                response = input("     Save this skill? [y/n/all/stop]: ").strip().lower()
            except (KeyboardInterrupt, EOFError):
                print("\n  Cancelled.")
                break

            if response in ["stop", "s", "q"]:
                print_info("  Stopped learning.")
                break

            save_all = response in ["a", "all", "always"]

            if response in ["y", "yes"] or save_all:
                save_result = confirm_and_save_skill(instruction, source="markdown")
                if save_result["success"]:
                    print_info("     ok Saved")
                    saved_count += 1
                else:
                    print_error(f"     {save_result.get('error', 'Failed')}")

                if save_all:
                    for remaining in skills_found[index:]:
                        save_result = confirm_and_save_skill(remaining, source="markdown")
                        if save_result["success"]:
                            print_info(f"     ok {remaining[:50]}...")
                            saved_count += 1
                    break
            else:
                print_info("     Skipped")

            print()

        return saved_count

    def _skill_clear(self, args):
        """Remove every configured skill."""
        from .skills import clear_skills

        result = clear_skills()
        if result["success"]:
            print_info("ok All skills cleared")
        else:
            print_error(result.get("error", "Failed to clear skills"))

    def _cmd_memory(self, agent, args=None):
        """Manage persistent memory (view/edit/forget/export)."""
        import os
        import subprocess
        import zipfile
        from datetime import datetime

        from .menu import interactive_menu, safe_input

        memory = get_runtime_context().get_memory()

        if not args:
            choice = interactive_menu(
                "MEMORY",
                [
                    ("view", "Dump current global/project memory status"),
                    ("edit", "Open memory files in default editor"),
                    ("forget", "Clear specific contexts or keys"),
                    ("export", "Zip and export current memory context"),
                ],
            )
            if choice is None:
                return
            args = [choice]

        action = args[0].lower()

        if action == "view":
            prefs = memory.global_mem.data.get("preferences", {})
            if prefs:
                global_lines = [f"  • {key}: {value}" for key, value in prefs.items()]
            else:
                global_lines = ["  No global preferences set."]
            print_block(("  ═══ GLOBAL MEMORY ═══", *global_lines), blank_after=False)

            patterns = memory.global_mem.data.get("learned_patterns", [])
            if patterns:
                pattern_lines = []
                for pattern in patterns[-5:]:
                    if isinstance(pattern, dict):
                        pattern_lines.append(
                            f"  • [{pattern.get('confidence', 'medium')}] {pattern.get('pattern')}"
                        )
                    else:
                        pattern_lines.append(f"  • {pattern}")
                print_block(("  ═══ LEARNED PATTERNS ═══", *pattern_lines), blank_after=False)

            project_lines = [
                f"  Active Project: {memory.project_mem.data.get('project', {}).get('name', 'Unknown')}"
            ]
            decisions = memory.project_mem.data.get("decisions", [])
            if decisions:
                project_lines.append(f"  Recent Decisions ({len(decisions)} total):")
                for decision in decisions[-3:]:
                    project_lines.append(
                        f"  • {decision.get('decision')} "
                        f"(Rationale: {decision.get('rationale', 'none')})"
                    )
            print_block(("  ═══ PROJECT MEMORY ═══", *project_lines))
            return

        if action == "edit":
            choice = interactive_menu(
                "EDIT MEMORY",
                [
                    ("project", "Edit agents.md (Project Context)"),
                    ("global", "Edit global_memory.json (Expert only)"),
                ],
            )
            if choice:
                editor = os.environ.get("EDITOR", "nano")
                try:
                    if choice == "project":
                        # Explicit user action — create the .radsim
                        # scaffolding (skeleton agents.md) if missing
                        memory.project_mem.ensure_initialized()
                        target_file = memory.project_mem.agents_file
                    else:
                        target_file = memory.global_mem.file_path
                    subprocess.call([editor, str(target_file)])
                    print_info("Memory file updated. Reloading memory system.")
                    memory.global_mem.data = memory.global_mem._load_json(memory.global_mem.file_path)
                    memory.project_mem.data = memory.project_mem._load_json(
                        memory.project_mem.json_file
                    )
                except Exception as error:
                    print_error(f"Could not open editor: {error}")
            return

        if action == "forget":
            choice = interactive_menu(
                "FORGET MEMORY",
                [
                    ("preference", "Forget a global preference"),
                    ("project", "Clear entire project memory"),
                ],
            )
            if choice == "preference":
                key = safe_input("  Key to forget: ")
                if key:
                    preferences = memory.global_mem.data.get("preferences", {})
                    if key in preferences:
                        del preferences[key]
                        memory.global_mem._save_json(memory.global_mem.file_path, memory.global_mem.data)
                        print_info(f"Forgotten preference: {key}")
                    else:
                        print_error(f"Key not found: {key}")
            elif choice == "project":
                confirm = safe_input("  Are you sure you want to clear this project's memory? [y/N]: ")
                if confirm and confirm.lower() in ("y", "yes"):
                    memory.clear_context(memory.project_mem.project_dir.name)
                    print_info(f"Cleared project memory for: {memory.project_mem.project_dir.name}")
            return

        if action == "export":
            export_name = f"radsim_memory_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
            try:
                with zipfile.ZipFile(export_name, "w") as zip_file:
                    if memory.global_mem.file_path.exists():
                        zip_file.write(memory.global_mem.file_path, "global_memory.json")
                    if memory.project_mem.json_file.exists():
                        zip_file.write(memory.project_mem.json_file, "project/memory.json")
                    if memory.project_mem.agents_file.exists():
                        zip_file.write(memory.project_mem.agents_file, "project/agents.md")
                print_info(f"Memory exported successfully to {export_name}")
            except Exception as error:
                print_error(f"Failed to export memory: {error}")
            return

        print_error(f"Unknown action: {action}")
        print_info("Use /memory for options")

    def _cmd_selfmod(self, agent, args=None):
        """View/edit RadSim source and custom prompt."""
        from .config import CUSTOM_PROMPT_FILE, PACKAGE_DIR
        from .menu import interactive_menu

        if not args:
            choice = interactive_menu(
                "SELF-MODIFICATION",
                [
                    ("path", "Show RadSim source directory"),
                    ("prompt", "View/edit custom prompt additions"),
                    ("list", "List RadSim source files"),
                ],
            )
            if choice is None:
                return
            args = [choice]

        action = args[0].lower()

        if action == "path":
            print_labeled_values(
                (("RadSim source:", PACKAGE_DIR), ("Custom prompt:", CUSTOM_PROMPT_FILE)),
                label_width=15,
            )
            return

        if action == "prompt":
            if CUSTOM_PROMPT_FILE.exists():
                content = CUSTOM_PROMPT_FILE.read_text(encoding="utf-8").strip()
                if content:
                    print_titled_block(
                        "CUSTOM PROMPT",
                        [f"    {line}" for line in content.splitlines()],
                    )
                else:
                    print_info("Custom prompt file exists but is empty.")
            else:
                print_info("No custom prompt configured yet.")

            print_info("To add custom prompt text, ask the agent to write to:")
            print_info(f"  {CUSTOM_PROMPT_FILE}")
            return

        if action == "list":
            source_files = sorted(PACKAGE_DIR.rglob("*.py"))
            print_titled_block(
                "RADSIM SOURCE FILES",
                [f"    {source_file.relative_to(PACKAGE_DIR)}" for source_file in source_files],
                footer=(f"  Total: {len(source_files)} Python files",),
            )
            return

        print_error(f"Unknown action: {action}")
        print_info("Use /selfmod for options")

    def _cmd_telegram(self, agent, args=None):
        """Configure Telegram bot notifications."""
        from .menu import interactive_menu, safe_input
        from .telegram import (
            is_listening,
            load_telegram_config,
            save_telegram_config,
            send_telegram_message,
            start_listening,
            stop_listening,
        )

        if not args:
            listen_label = "listen off" if is_listening() else "listen on"
            listen_desc = (
                "Stop receiving messages" if is_listening() else "Start receiving messages"
            )
            choice = interactive_menu(
                "TELEGRAM",
                [
                    ("setup", "Configure bot token and chat ID"),
                    (listen_label, listen_desc),
                    ("test", "Send a test message"),
                    ("send", "Send a custom message"),
                    ("status", "Check current configuration"),
                ],
            )
            if choice is None:
                return
            args = choice.split()

        action = args[0].lower()

        if action == "setup":
            print_titled_block(
                "SECURITY WARNING",
                (
                    "  - Your bot token grants full control of your Telegram bot",
                    "  - Token is stored in ~/.radsim/.env (chmod 600, never committed to git)",
                    "  - Messages are sent over HTTPS but NOT end-to-end encrypted",
                    "  - Anyone with the token can impersonate your bot",
                    "  - Do NOT share your bot token publicly",
                ),
            )
            token = safe_input("  Bot token (from @BotFather): ")
            if token is None:
                return
            chat_id = safe_input("  Chat ID (from @userinfobot): ")
            if chat_id is None:
                return
            try:
                save_telegram_config(token.strip(), chat_id.strip())
            except ValueError as error:
                print_error(str(error))
                return
            print()
            print_info("Telegram configured. Test with: /telegram test")
            return

        if action == "listen":
            toggle = args[1].lower() if len(args) >= 2 else ("off" if is_listening() else "on")

            if toggle == "on":
                result = start_listening()
                if result["success"]:
                    agent.start_telegram_processor()
                    lines = (
                        "  ok Telegram listener: ON", "  Receiving messages from your Telegram bot.",
                        "  Messages will appear in your RadSim session.", "  Use /telegram listen off to stop.",
                    )
                    print_block(lines)
                else:
                    print_error(f"Failed to start: {result['error']}")
            elif toggle == "off":
                stop_listening()
                print_block(("  ok Telegram listener: OFF", "  No longer receiving Telegram messages."))
            else:
                print_error("Use: /telegram listen on  or  /telegram listen off")
            return

        if action == "test":
            result = send_telegram_message("RadSim test - Telegram integration is working.")
            if result["success"]:
                print_info("Test message sent successfully.")
            else:
                print_error(f"Failed: {result['error']}")
            return

        if action == "send":
            if len(args) >= 2:
                message = " ".join(args[1:])
            else:
                message = safe_input("  Message: ")
                if message is None:
                    return
            result = send_telegram_message(message)
            if result["success"]:
                print_info("Message sent.")
            else:
                print_error(f"Failed: {result['error']}")
            return

        if action == "status":
            token, chat_id = load_telegram_config()
            if token:
                token_display = token[:8] + "..." + token[-4:] if len(token) > 12 else "***"
            else:
                token_display = "Not configured"
            print_labeled_values(
                (
                    ("Bot Token:", token_display),
                    ("Chat ID:", chat_id or "Not configured"),
                    ("Listening:", "ON" if is_listening() else "OFF"),
                ),
                label_width=12,
            )
            return

        print_error(f"Unknown action: {action}")
        print_info("Use /telegram for options")

    def _cmd_hook(self, agent, args=None):
        """Create and manage lifecycle hooks."""
        if not args:
            args = self._prompt_hook_action()
            if args is None:
                return

        action = args[0].lower()
        handlers = {
            "list": self._hook_list,
            "add": self._hook_add,
            "toggle": self._hook_toggle,
            "remove": self._hook_remove,
            "on": lambda rest: self._hook_set_enabled(rest, True),
            "off": lambda rest: self._hook_set_enabled(rest, False),
        }
        handler = handlers.get(action)
        if handler is None:
            print_error(f"Unknown action: {action}")
            print_info("Usage: /hook [list | add | toggle | remove | on | off]")
            return
        handler(args[1:])

    def _prompt_hook_action(self):
        """Show the hooks menu and return the equivalent command args."""
        from .menu import interactive_menu

        choice = interactive_menu(
            "HOOKS",
            [
                ("list", "Show configured hooks"),
                ("add", "Create a new hook"),
                ("toggle", "Switch hooks on/off"),
                ("remove", "Delete a hook"),
            ],
        )
        if choice is None:
            return None
        return [choice]

    def _pick_hook_name(self, title):
        """Let the user pick one hook by menu; None when cancelled or empty."""
        from .menu import interactive_menu
        from .user_hooks import load_user_hooks

        hooks = load_user_hooks()
        if not hooks:
            print_info("No hooks configured. Use /hook add to create one.")
            return None
        return interactive_menu(
            title,
            [(hook.name, f"{hook.event} — {hook.command[:50]}") for hook in hooks],
        )

    def _hook_list(self, args):
        """Show every configured hook and how to use them."""
        from .user_hooks import HOOKS_FILE, load_user_hooks

        hooks = load_user_hooks()
        if not hooks:
            print()
            print_info("No hooks configured. Use /hook add to create one.")
            return
        lines = []
        for hook in hooks:
            state = "on " if hook.enabled else "off"
            lines.extend((f"  [{state}] {hook.name}  ({hook.event}, matcher: {hook.matcher})", f"        {hook.command}"))
        print_block(lines)
        print_info(f"Stored in {HOOKS_FILE}")
        print_info("/hook toggle switches hooks on/off; /hook remove deletes one.")

    def _hook_toggle(self, args):
        """Arrow-key on/off switches for every hook, like /settings security."""
        from .menu import toggle_menu
        from .user_hooks import load_user_hooks, set_user_hook_enabled

        hooks = load_user_hooks()
        if not hooks:
            print_info("No hooks configured. Use /hook add to create one.")
            return

        items = [
            {
                "key": hook.name,
                "label": f"{hook.name} ({hook.event}: {hook.command[:40]})",
                "value": hook.enabled,
            }
            for hook in hooks
        ]
        states = toggle_menu("HOOKS ON/OFF", items)
        if states is None:
            print_info("Cancelled.")
            return

        changed = 0
        for hook in hooks:
            new_state = states.get(hook.name, hook.enabled)
            if new_state != hook.enabled:
                set_user_hook_enabled(hook.name, new_state)
                changed += 1
        print_info(f"{changed} hook(s) updated." if changed else "No changes.")

    def _hook_add(self, args):
        """Add a hook: /hook add <name> <event> <matcher> <command...> or interactive."""
        from .user_hooks import DEFAULT_TIMEOUT_SECONDS, VALID_EVENTS, add_user_hook

        if len(args) >= 4:
            name, event, matcher = args[0], args[1], args[2]
            command = " ".join(args[3:])
        else:
            fields = self._prompt_hook_fields(VALID_EVENTS)
            if fields is None:
                print_info("Cancelled.")
                return
            name, event, matcher, command = fields

        from .safety import ask_confirmation

        print()
        print_info(f"Hook '{name}' will run on {event} (matcher: {matcher}):")
        print(f"    {command}")
        if ask_confirmation("  Save this hook?") != "yes":
            print_info("Cancelled.")
            return

        result = add_user_hook(name, event, matcher, command, DEFAULT_TIMEOUT_SECONDS)
        if result["success"]:
            print_info(f"Hook '{name}' saved.")
        else:
            print_error(result["error"])

    def _prompt_hook_fields(self, valid_events):
        """Interactively collect hook fields; None cancels."""
        from .menu import interactive_menu, safe_input
        from .user_hooks import TOOL_EVENTS

        event = interactive_menu(
            "HOOK EVENT",
            [(event, f"Fires on {event.replace('_', ' ')}") for event in valid_events],
        )
        if event is None:
            return None
        name = safe_input("  Hook name (letters, digits, - _): ")
        if not name:
            return None
        if event in TOOL_EVENTS:
            matcher = safe_input("  Tool matcher (glob, e.g. run_shell_command or git_* or *): ")
            if matcher is None:
                return None
        else:
            matcher = "*"  # session events fire unconditionally
        command = safe_input("  Shell command to run: ")
        if not command:
            return None
        return name.strip(), event, (matcher.strip() or "*"), command.strip()

    def _hook_remove(self, args):
        """Delete a hook, offering a picker when no name is given."""
        from .user_hooks import remove_user_hook

        name = args[0] if args else self._pick_hook_name("REMOVE WHICH HOOK?")
        if not name:
            return
        result = remove_user_hook(name)
        if result["success"]:
            print_info(f"Hook '{name}' removed.")
        else:
            print_error(result["error"])

    def _hook_set_enabled(self, args, enabled):
        """Toggle a hook on or off, offering a picker when no name is given."""
        from .user_hooks import set_user_hook_enabled

        action = "TURN ON" if enabled else "TURN OFF"
        name = args[0] if args else self._pick_hook_name(f"{action} WHICH HOOK?")
        if not name:
            return
        result = set_user_hook_enabled(name, enabled)
        if result["success"]:
            print_info(f"Hook '{name}' is now {'enabled' if enabled else 'disabled'}.")
        else:
            print_error(result["error"])
