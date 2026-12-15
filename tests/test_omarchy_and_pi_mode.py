"""Tests for Omarchy Linux integration and Pi-style direct execution mode."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from radsim.agent import RadSimAgent
from radsim.agent_config import DEFAULT_CONFIG, get_agent_config_manager
from radsim.agent_runtime import expand_at_file_mentions
from radsim.commands import CommandRegistry
from radsim.config import Config
from radsim.omarchy import (
    discover_agent_skills,
    format_discovered_skills_for_prompt,
    install_omarchy_launcher,
    load_omarchy_colors,
    omarchy_theme_name,
    read_global_agents_md,
    read_project_context_files,
)
from radsim.prompts import get_system_prompt
from radsim.safety import confirm_action, confirm_write, is_path_safe
from radsim.sessions import (
    generate_session_id,
    latest_session_for_cwd,
    list_sessions,
    load_session,
    save_session,
)
from radsim.theme import load_active_palette, load_active_palette_name
from radsim.tools.file_ops import read_file, write_file
from radsim.tools.sandbox import (
    build_bwrap_arguments,
    sandbox_requested,
    set_auto_mode,
    wrap_shell_arguments,
)
from radsim.tools.validation import is_protected_path, validate_path, validate_shell_command

pytestmark = pytest.mark.production_defaults


class TestPiStyleDirectDefaults:
    def test_default_config_is_direct_mode(self):
        assert DEFAULT_CONFIG["security_level"] == "direct"
        assert DEFAULT_CONFIG["workspace"]["allow_outside_cwd"] is True
        assert DEFAULT_CONFIG["shell_commands"]["strict_validation"] is False
        assert DEFAULT_CONFIG["confirmations"]["shell_commands"] is False
        assert DEFAULT_CONFIG["confirmations"]["file_deletion"] is True
        assert DEFAULT_CONFIG["confirmations"]["file_writes"] is False
        assert DEFAULT_CONFIG["sandbox"]["auto_mode"] is False

        mgr = get_agent_config_manager()
        assert mgr.is_direct_mode() is True
        assert mgr.allows_outside_cwd() is True
        assert mgr.strict_shell_validation() is False

    def test_full_posix_shell_syntax_allowed_in_direct_mode(self, posix_shell_policy):
        commands = [
            'echo "$HOME"',
            "echo $(uname -s)",
            "echo `date`",
            "for f in a b; do echo $f; done",
            'python3 -c "print(1 + 1)"',
            "ls ../",
            "printf 'line1\nline2\n'",
            "echo {one,two}",
        ]
        for cmd in commands:
            ok, err = validate_shell_command(cmd)
            assert ok is True, f"Expected direct mode to allow {cmd!r}, got: {err}"

    def test_catastrophic_commands_still_blocked_in_direct_mode(self, posix_shell_policy):
        for cmd in ("rm -rf /", "mkfs.ext4 /dev/sda1", ":(){ :|:& };:", "chmod -R 777 /"):
            ok, err = validate_shell_command(cmd)
            assert ok is False, f"Catastrophic command must stay blocked: {cmd!r}"
            assert err

    def test_outside_cwd_and_tilde_paths_allowed_in_direct_mode(self, tmp_path, monkeypatch):
        project = tmp_path / "project"
        external = tmp_path / "external"
        project.mkdir()
        external.mkdir()
        target = external / "notes.txt"
        target.write_text("hello from outside cwd", encoding="utf-8")

        monkeypatch.chdir(project)

        ok, resolved, err = validate_path(str(target))
        assert ok is True, err
        assert resolved == target.resolve()

        res = read_file(str(target))
        assert res["success"] is True
        assert res["content"] == "hello from outside cwd"

        written = write_file(str(external / "out.txt"), "direct write ok")
        assert written["success"] is True
        assert (external / "out.txt").read_text(encoding="utf-8") == "direct write ok"

    def test_project_env_writable_but_radsim_env_protected_in_direct_mode(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        env_file = tmp_path / ".env"

        assert is_path_safe(str(env_file)) == (True, None)
        assert is_protected_path(str(env_file))[0] is False

        radsim_env = get_agent_config_manager().config_dir / ".env"
        assert is_path_safe(str(radsim_env))[0] is False
        assert is_protected_path(str(radsim_env))[0] is True

    def test_confirmations_bypassed_in_direct_mode_and_restored_in_safe_mode(self, tmp_path):
        target = tmp_path / "sample.py"
        cfg = Config(provider="openrouter", api_key="k", model="z-ai/glm-5.3")

        assert confirm_action("Run action?", config=cfg) is True
        assert confirm_write(str(target), "print('ok')\n", config=cfg) is True

        # Opting into safe mode restores prompts and CWD boundaries
        get_agent_config_manager().set_security_level("balanced")
        assert get_agent_config_manager().is_direct_mode() is False
        assert get_agent_config_manager().allows_outside_cwd() is False
        assert is_path_safe(".env")[0] is False

    def test_direct_mode_runs_everyday_shell_freely_but_confirms_deletions_and_destructive_cmds(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        doomed = tmp_path / "temp.txt"
        doomed.write_text("bye", encoding="utf-8")

        cfg = Config(provider="openrouter", api_key="k", model="z-ai/glm-5.3", auto_confirm=False)
        with patch("radsim.agent.create_client", return_value=MagicMock()):
            agent = RadSimAgent(cfg)

        # Everyday shell (including python3 -c, $VAR, pipes) runs directly without prompting
        shell_res = agent._handle_shell_command({"command": 'VAR=ok; echo "$VAR"'})
        assert shell_res["success"] is True
        assert shell_res["stdout"].strip() == "ok"

        # Deletions and genuinely destructive commands still ask for confirmation unless --yes
        with patch("radsim.agent_tool_handlers.ask_confirmation", return_value="no") as mock_ask:
            del_res = agent._handle_delete({"file_path": str(doomed)})
            assert del_res["success"] is False
            assert doomed.exists()
            mock_ask.assert_called_once()

        with patch("radsim.agent_tool_handlers.ask_confirmation", return_value="no") as mock_ask:
            rm_res = agent._handle_shell_command({"command": f"rm -f {doomed}"})
            assert rm_res["success"] is False
            assert doomed.exists()
            mock_ask.assert_called_once()

        with patch("radsim.agent_tool_handlers.ask_confirmation", return_value="no") as mock_ask:
            fp_res = agent._handle_shell_command({"command": "git push --force origin main"})
            assert fp_res["success"] is False
            mock_ask.assert_called_once()

        # Explicit --yes (auto_confirm=True) approves without prompting
        agent.config.auto_confirm = True
        del_ok = agent._handle_delete({"file_path": str(doomed)})
        assert del_ok["success"] is True
        assert not doomed.exists()


class TestLinuxSandboxSupport:
    def test_sandbox_off_by_default_does_not_block_linux_auto_mode(self):
        set_auto_mode(True)
        assert sandbox_requested() is False
        args = ["bash", "-c", "echo hi"]
        assert wrap_shell_arguments(args, "/tmp") == args

    def test_bwrap_arguments_confine_writes(self, tmp_path):
        argv = build_bwrap_arguments(["bash", "-c", "echo hi"], str(tmp_path))
        assert argv[0] == "bwrap"
        assert "--ro-bind" in argv
        assert "--bind" in argv
        assert str(tmp_path.resolve()) in argv
        assert argv[-3:] == ["bash", "-c", "echo hi"]


class TestOmarchyIntegration:
    def test_live_omarchy_theme_loading(self, tmp_path, monkeypatch):
        state_dir = tmp_path / "state"
        theme_dir = state_dir / "omarchy" / "current" / "theme"
        theme_dir.mkdir(parents=True)
        (state_dir / "omarchy" / "current" / "theme.name").write_text("golden-mountains\n")
        (theme_dir / "colors.toml").write_text(
            'mode = "dark"\n'
            'accent = "#4cc2ff"\n'
            'magenta = "#b884e6"\n'
            'green = "#6db876"\n'
            'yellow = "#e6aa42"\n'
            'red = "#e85d68"\n'
            'dark_foreground = "#8b92a0"\n'
            'lighter_background = "#24272f"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("XDG_STATE_HOME", str(state_dir))
        monkeypatch.setattr("radsim.theme.is_omarchy", lambda: True)

        assert omarchy_theme_name() == "golden-mountains"
        colors = load_omarchy_colors()
        assert colors is not None
        assert colors["primary"] == "#4cc2ff"
        assert colors["accent"] == "#b884e6"
        assert load_active_palette_name() == "omarchy"
        palette = load_active_palette()
        assert "golden-mountains" in palette["label"]
        assert palette["colors"]["primary"] == "#4cc2ff"

    def test_global_agents_md_ignores_blank_omarchy_placeholder(self, tmp_path, monkeypatch):
        agents_dir = tmp_path / ".agents"
        agents_dir.mkdir()
        agents_md = agents_dir / "AGENTS.md"
        agents_md.write_text(
            "<!-- Your instructions for every coding agent. Omarchy links this file into each "
            "agent harness (Claude Code, Codex, Pi, OpenCode, and the rest), so what you write "
            "here applies to all of them. -->\n",
            encoding="utf-8",
        )
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert read_global_agents_md() == ""

        agents_md.write_text("Always prefer concise Arch Linux commands.\n", encoding="utf-8")
        assert "concise Arch Linux commands" in read_global_agents_md()

    def test_project_context_files_reads_agents_and_claude_md(self, tmp_path):
        (tmp_path / "AGENTS.md").write_text("Project agent rules", encoding="utf-8")
        (tmp_path / "CLAUDE.md").write_text("Claude project notes", encoding="utf-8")

        entries = read_project_context_files(tmp_path)
        contents = [c for _p, c in entries]
        assert "Project agent rules" in contents
        assert "Claude project notes" in contents

    def test_discover_agent_skills_parses_frontmatter_and_injects_into_prompt(self, tmp_path, monkeypatch):
        skill_dir = tmp_path / ".agents" / "skills" / "omarchy-custom"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\n"
            "name: omarchy-custom\n"
            "description: >\n"
            "  Customize Omarchy desktop settings\n"
            "  and Hyprland keybindings.\n"
            "---\n"
            "# Body\n",
            encoding="utf-8",
        )
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        monkeypatch.chdir(tmp_path)

        skills = discover_agent_skills(project_dir=tmp_path)
        assert len(skills) == 1
        assert skills[0].name == "omarchy-custom"
        assert "Hyprland keybindings" in skills[0].description

        rendered = format_discovered_skills_for_prompt(skills)
        assert "omarchy-custom" in rendered

        prompt_with_skills = get_system_prompt()
        assert "omarchy-custom" in prompt_with_skills

        prompt_without_skills = get_system_prompt(no_skills=True)
        assert "omarchy-custom" not in prompt_without_skills

    def test_install_omarchy_launcher_creates_desktop_entry(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/omarchy-launch-tui" if name == "omarchy-launch-tui" else None)

        desktop = install_omarchy_launcher()
        assert desktop.is_file()
        content = desktop.read_text(encoding="utf-8")
        assert "omarchy-launch-tui --app-id=org.omarchy.agent radsim" in content


class TestPiStyleSessionsMentionsAndCommands:
    def test_session_save_load_prefix_and_latest_for_cwd(self, tmp_path):
        sessions_dir = tmp_path / "sessions"
        project_dir = tmp_path / "proj"
        project_dir.mkdir()

        sid = generate_session_id()
        msgs = [
            {"role": "user", "content": "Build an Omarchy widget"},
            {"role": "assistant", "content": "On it!"},
        ]
        saved = save_session(
            sid,
            msgs,
            cwd=project_dir,
            provider="openrouter",
            model="z-ai/glm-5.3",
            sessions_dir=sessions_dir,
        )
        assert saved is not None and saved.is_file()

        loaded = load_session(sid[:12], sessions_dir=sessions_dir)
        assert loaded is not None
        assert loaded["id"] == sid
        assert loaded["title"] == "Build an Omarchy widget"
        assert len(loaded["messages"]) == 2

        latest = latest_session_for_cwd(project_dir, sessions_dir=sessions_dir)
        assert latest is not None and latest["id"] == sid
        assert len(list_sessions(cwd=project_dir, sessions_dir=sessions_dir)) == 1

    def test_expand_at_file_mentions(self, tmp_path):
        f = tmp_path / "hello.py"
        f.write_text("print('hi')\n", encoding="utf-8")

        expanded, attached = expand_at_file_mentions(
            "Review @hello.py and email test@example.com or @missing.py",
            base_dir=tmp_path,
        )
        assert attached == [f.resolve()]
        assert '<file path="hello.py">' in expanded
        assert "print('hi')" in expanded

    def test_pi_slash_commands_direct_safe_thinking_theme(self, tmp_path, monkeypatch):
        registry = CommandRegistry()
        agent = SimpleNamespace(
            config=Config(provider="openrouter", api_key="k", model="z-ai/glm-5.3"),
            client=SimpleNamespace(reasoning_effort="medium"),
            messages=[],
            session_id=None,
        )

        assert registry.handle_input("/safe", agent) is True
        assert agent.config.safe_mode is True
        assert get_agent_config_manager().get("security_level") == "balanced"

        assert registry.handle_input("/direct", agent) is True
        assert agent.config.safe_mode is False
        assert get_agent_config_manager().get("security_level") == "direct"

        assert registry.handle_input("/thinking high", agent) is True
        assert agent.config.reasoning_effort == "high"

        assert registry.handle_input("/theme omarchy", agent) is True
        assert load_active_palette_name() == "omarchy"


class TestGhosttyBannerDesign:
    def test_banner_renders_nano_banana_truecolor_halfblock_and_hairline(self):
        from radsim.banner import (
            BANNER_HEIGHT,
            EMBLEM_PIXELS,
            _active_rgb_palette,
            _render_banner_frame,
            _render_hairline,
            render_compact_gradient_wordmark,
        )

        assert len(EMBLEM_PIXELS) == 12
        assert all(len(row) == 14 for row in EMBLEM_PIXELS)

        colors = _active_rgb_palette()
        frame = _render_banner_frame(colors, sheen_center=20.0, truecolor=True)
        assert len(frame) == BANNER_HEIGHT
        assert any("\x1b[38;2;" in line for line in frame)
        assert any("\x1b[48;2;" in line for line in frame)
        assert any("▀" in line for line in frame)

        hairline = _render_hairline(colors, progress=1.0, truecolor=True)
        assert "◈" in hairline
        assert "─" in hairline

        compact = render_compact_gradient_wordmark()
        assert "RADSIM" in compact

    def test_banner_builds_kitty_graphics_emblem_sequence_for_ghostty(self, monkeypatch):
        from radsim import banner

        assert banner._EMBLEM_PNG_PATH.is_file()

        seq = banner._build_kitty_graphics_sequence(b"\x89PNG\r\n\x1a\nfake", rows=6)
        assert seq.startswith("\x1b_Ga=T,f=100,r=6,C=1,q=2,m=0;")
        assert seq.endswith("\x1b\\")

        monkeypatch.setattr(banner, "supports_color", lambda: True)
        monkeypatch.setattr(banner.sys.stdout, "isatty", lambda: True)
        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.delenv("STY", raising=False)
        monkeypatch.setenv("TERM_PROGRAM", "ghostty")
        assert banner.supports_kitty_graphics() is True

        monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1,0")
        assert banner.supports_kitty_graphics() is False


