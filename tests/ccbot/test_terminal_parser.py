"""Tests for terminal_parser — regex-based detection of Claude Code UI elements."""

import pytest

from ccbot.terminal_parser import (
    BUSY_STATUS,
    extract_bash_output,
    extract_interactive_content,
    is_interactive_ui,
    parse_status_line,
    strip_pane_chrome,
)

# ── parse_status_line ────────────────────────────────────────────────────


class TestParseStatusLine:
    @pytest.mark.parametrize(
        ("spinner", "rest", "expected"),
        [
            ("·", "Working on task", "Working on task"),
            ("✻", "  Reading file  ", "Reading file"),
            ("✽", "Thinking deeply", "Thinking deeply"),
            ("✶", "Analyzing code", "Analyzing code"),
            ("✳", "Processing input", "Processing input"),
            ("✢", "Building project", "Building project"),
        ],
    )
    def test_spinner_chars(self, spinner: str, rest: str, expected: str, chrome: str):
        pane = f"some output\n{spinner}{rest}\n{chrome}"
        assert parse_status_line(pane) == expected

    @pytest.mark.parametrize(
        "pane",
        [
            pytest.param("just normal text\nno spinners here\n", id="no_spinner"),
            pytest.param("", id="empty"),
        ],
    )
    def test_returns_none(self, pane: str):
        assert parse_status_line(pane) is None

    def test_no_chrome_returns_none(self):
        """Without chrome separator, status can't be determined."""
        pane = "output\n✻ Doing work\nno chrome here\n"
        assert parse_status_line(pane) is None

    def test_blank_line_between_status_and_chrome(self, chrome: str):
        """Status line with blank lines before separator."""
        pane = f"output\n✻ Doing work\n\n{chrome}"
        assert parse_status_line(pane) == "Doing work"

    def test_idle_no_status(self, chrome: str):
        """Idle pane (no status line above chrome) returns None."""
        pane = f"some output\n● Tool result\n{chrome}"
        assert parse_status_line(pane) is None

    def test_false_positive_bullet(self, chrome: str):
        """· in regular output must NOT be detected as status."""
        pane = f"· bullet point one\n· bullet point two\nsome result\n{chrome}"
        assert parse_status_line(pane) is None

    _NOTICE = " " * 100 + "◐ medium · /effort"
    _CUT_NOTICE = (
        "  tmux focus-events off · add 'set -g focus-events on' to ~/.tmux.conf and re…"
    )
    _TIP = "  ⎿ \xa0Tip: Use /color and /rename to tell your sessions apart"
    _SEPARATOR = "─" * 40
    _BUSY_CHROME = (
        f"{_SEPARATOR}\n❯ \n{_SEPARATOR}\n"
        "  [Opus 4.6] Context: 50%\n"
        "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ← 2 agents\n"
    )

    # ── service rows between the status line and the separator ──

    def test_notice_row_between_status_and_chrome(self, chrome: str):
        """A right-aligned notice under the status line is skipped."""
        pane = f"output\n✢ Befuddling…\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) == "Befuddling…"

    def test_notice_row_and_blank_line(self, chrome: str):
        pane = f"output\n✻ Computing… (2s · ↓ 28 tokens)\n\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) == "Computing… (2s · ↓ 28 tokens)"

    def test_tip_row_between_status_and_chrome(self, chrome: str):
        """The tip row under the spinner is skipped."""
        pane = f"output\n✶ Brewing…\n{self._TIP}\n{chrome}"
        assert parse_status_line(pane) == "Brewing…"

    def test_tip_row_and_notice_row(self, chrome: str):
        pane = f"output\n✶ Brewing…\n{self._TIP}\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) == "Brewing…"

    def test_tip_row_and_cut_notice_row(self, chrome: str):
        """In a narrow pane the notice is cut to the pane width, not right-aligned."""
        pane = f"output\n✶ Brewing…\n{self._TIP}\n{self._CUT_NOTICE}\n{chrome}"
        assert parse_status_line(pane) == "Brewing…"

    def test_service_rows_in_any_order(self, chrome: str):
        pane = f"✶ Brewing…\n{self._NOTICE}\n{self._TIP}\n{chrome}"
        assert parse_status_line(pane) == "Brewing…"

    def test_three_rows_between_is_too_many(self, chrome: str):
        pane = f"✶ Brewing…\nrow one\nrow two\nrow three\n{chrome}"
        assert parse_status_line(pane) is None

    def test_notice_row_idle(self, chrome: str):
        """Notice row with ordinary output above it: no status."""
        pane = f"some output\n● Tool result\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) is None

    def test_tool_result_row_is_not_a_status(self, chrome: str):
        """An idle pane ending in a tool result row has no status."""
        pane = f"● Bash(ls)\n  ⎿  file.txt\n{chrome}"
        assert parse_status_line(pane) is None

    def test_indented_bullet_past_service_row_is_not_a_status(self, chrome: str):
        """Past a service row the spinner must be in column 0."""
        pane = f"  · bullet point…\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) is None

    def test_line_without_ellipsis_past_service_row_is_not_a_status(self, chrome: str):
        """Past a service row a status line must have its ellipsis."""
        pane = f"✻ Doing work\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) is None

    # ── the plain-asterisk spinner frame ──

    def test_ascii_spinner_frame(self, chrome: str):
        pane = f"output\n* Wrangling… (2s · ↓ 16 tokens)\n{chrome}"
        assert parse_status_line(pane) == "Wrangling… (2s · ↓ 16 tokens)"

    def test_ascii_spinner_frame_above_service_rows(self, chrome: str):
        pane = f"output\n* Wrangling…\n{self._TIP}\n{self._CUT_NOTICE}\n{chrome}"
        assert parse_status_line(pane) == "Wrangling…"

    @pytest.mark.parametrize(
        "bullet",
        [
            pytest.param("* bullet point", id="no_ellipsis"),
            pytest.param("  * indented, with dots…", id="indented"),
        ],
    )
    def test_asterisk_bullet_is_not_a_status(self, bullet: str, chrome: str):
        pane = f"some output\n{bullet}\n{chrome}"
        assert parse_status_line(pane) is None

    # ── the summary left when a turn ends ──

    @pytest.mark.parametrize(
        "summary",
        [
            "✻ Cooked for 3s · done 2:38 PM",
            "✻ Sautéed for 2s · done 2:55 PM",
            "✻ Brewed for 1m 5s",
            "✻ Crunched for 7s",
        ],
    )
    def test_turn_summary_is_not_a_status(self, summary: str, chrome: str):
        pane = f"  last line of the reply\n\n{summary}\n\n{chrome}"
        assert parse_status_line(pane) is None

    def test_turn_summary_under_notice_row(self, chrome: str):
        pane = f"✻ Cooked for 3s · done 2:38 PM\n{self._NOTICE}\n{chrome}"
        assert parse_status_line(pane) is None

    def test_status_with_for_and_ellipsis_is_kept(self, chrome: str):
        pane = f"output\n✻ Waiting for 2s…\n{chrome}"
        assert parse_status_line(pane) == "Waiting for 2s…"

    # ── the footer's busy hint ──

    def test_busy_footer_without_status_line(self):
        """While a reply streams the spinner row is hidden; the footer still says busy."""
        pane = f"  streamed reply text\n{self._BUSY_CHROME}"
        assert parse_status_line(pane) == BUSY_STATUS

    def test_status_line_wins_over_busy_footer(self):
        pane = f"output\n✻ Wrangling… (8s · ↓ 527 tokens)\n{self._BUSY_CHROME}"
        assert parse_status_line(pane) == "Wrangling… (8s · ↓ 527 tokens)"

    def test_turn_summary_with_busy_footer(self):
        pane = f"✻ Cooked for 3s · done 2:38 PM\n{self._BUSY_CHROME}"
        assert parse_status_line(pane) == BUSY_STATUS

    def test_busy_hint_in_output_is_ignored(self, chrome: str):
        pane = f"  press esc to interrupt the run\n{chrome}"
        assert parse_status_line(pane) is None

    def test_busy_hint_in_prompt_box_is_ignored(self):
        pane = (
            f"output\n{self._SEPARATOR}\n❯ esc to interrupt\n{self._SEPARATOR}\n"
            "  [Opus 4.6] Context: 50%\n"
        )
        assert parse_status_line(pane) is None

    def test_uses_fixture(self, sample_pane_status_line: str):
        assert parse_status_line(sample_pane_status_line) == "Reading file src/main.py"


# ── extract_interactive_content ──────────────────────────────────────────


class TestExtractInteractiveContent:
    def test_exit_plan_mode(self, sample_pane_exit_plan: str):
        result = extract_interactive_content(sample_pane_exit_plan)
        assert result is not None
        assert result.name == "ExitPlanMode"
        assert "Would you like to proceed?" in result.content
        assert "ctrl-g to edit in" in result.content

    def test_exit_plan_mode_variant(self):
        pane = (
            "  Claude has written up a plan\n  ─────\n  Details here\n  Esc to cancel\n"
        )
        result = extract_interactive_content(pane)
        assert result is not None
        assert result.name == "ExitPlanMode"
        assert "Claude has written up a plan" in result.content

    def test_ask_user_multi_tab(self, sample_pane_ask_user_multi_tab: str):
        result = extract_interactive_content(sample_pane_ask_user_multi_tab)
        assert result is not None
        assert result.name == "AskUserQuestion"
        assert "←" in result.content

    def test_ask_user_single_tab(self, sample_pane_ask_user_single_tab: str):
        result = extract_interactive_content(sample_pane_ask_user_single_tab)
        assert result is not None
        assert result.name == "AskUserQuestion"
        assert "Enter to select" in result.content

    def test_permission_prompt(self, sample_pane_permission: str):
        result = extract_interactive_content(sample_pane_permission)
        assert result is not None
        assert result.name == "PermissionPrompt"
        assert "Do you want to proceed?" in result.content

    def test_restore_checkpoint(self):
        pane = (
            "  Restore the code to a previous state?\n"
            "  ─────\n"
            "  Some details\n"
            "  Enter to continue\n"
        )
        result = extract_interactive_content(pane)
        assert result is not None
        assert result.name == "RestoreCheckpoint"
        assert "Restore the code" in result.content

    def test_settings(self):
        pane = "  Settings: press tab to cycle\n  ─────\n  Option 1\n  Esc to cancel\n"
        result = extract_interactive_content(pane)
        assert result is not None
        assert result.name == "Settings"
        assert "Settings:" in result.content

    def test_settings_model_picker(self, sample_pane_settings: str):
        result = extract_interactive_content(sample_pane_settings)
        assert result is not None
        assert result.name == "Settings"
        assert "Select model" in result.content
        assert "Sonnet" in result.content
        assert "Enter to confirm" in result.content

    def test_settings_esc_to_cancel_bottom(self):
        pane = (
            "  Settings: press tab to cycle\n"
            "  ─────\n"
            "  Model\n"
            "  ─────\n"
            "  ● claude-sonnet-4-20250514\n"
            "  ○ claude-opus-4-20250514\n"
            "  Esc to cancel\n"
        )
        result = extract_interactive_content(pane)
        assert result is not None
        assert result.name == "Settings"
        assert "Esc to cancel" in result.content

    def test_settings_esc_to_exit_bottom(self):
        pane = (
            "  Settings: press tab to cycle\n"
            "  ─────\n"
            "  Model\n"
            "  ─────\n"
            "  ● Default (Opus 4.6)\n"
            "  ○ claude-sonnet-4-20250514\n"
            "\n"
            "  Enter to confirm · Esc to exit\n"
        )
        result = extract_interactive_content(pane)
        assert result is not None
        assert result.name == "Settings"
        assert "Enter to confirm" in result.content

    @pytest.mark.parametrize(
        "pane",
        [
            pytest.param("$ echo hello\nhello\n$\n", id="no_ui"),
            pytest.param("", id="empty"),
        ],
    )
    def test_returns_none(self, pane: str):
        assert extract_interactive_content(pane) is None

    def test_min_gap_too_small_returns_none(self):
        pane = "  Do you want to proceed?\n  Esc to cancel\n"
        assert extract_interactive_content(pane) is None


# ── is_interactive_ui ────────────────────────────────────────────────────


class TestIsInteractiveUI:
    def test_true_when_ui_present(self, sample_pane_exit_plan: str):
        assert is_interactive_ui(sample_pane_exit_plan) is True

    def test_false_when_no_ui(self, sample_pane_no_ui: str):
        assert is_interactive_ui(sample_pane_no_ui) is False

    def test_settings_is_interactive(self, sample_pane_settings: str):
        assert is_interactive_ui(sample_pane_settings) is True

    def test_false_for_empty_string(self):
        assert is_interactive_ui("") is False


# ── strip_pane_chrome ───────────────────────────────────────────────────


class TestStripPaneChrome:
    def test_strips_from_separator(self):
        lines = [
            "some output",
            "more output",
            "─" * 30,
            "❯",
            "─" * 30,
            "  [Opus 4.6] Context: 34%",
        ]
        assert strip_pane_chrome(lines) == ["some output", "more output"]

    def test_no_separator_returns_all(self):
        lines = ["line 1", "line 2", "line 3"]
        assert strip_pane_chrome(lines) == lines

    def test_short_separator_not_triggered(self):
        lines = ["output", "─" * 10, "more output"]
        assert strip_pane_chrome(lines) == lines

    def test_only_searches_last_10_lines(self):
        # Separator at line 0 with 15 lines total — outside the last-10 window
        lines = ["─" * 30] + [f"line {i}" for i in range(14)]
        assert strip_pane_chrome(lines) == lines


# ── extract_bash_output ─────────────────────────────────────────────────


class TestExtractBashOutput:
    def test_extracts_command_output(self):
        pane = "some context\n! echo hello\n⎿ hello\n"
        result = extract_bash_output(pane, "echo hello")
        assert result is not None
        assert "! echo hello" in result
        assert "hello" in result

    def test_command_not_found_returns_none(self):
        pane = "some context\njust normal output\n"
        assert extract_bash_output(pane, "echo hello") is None

    def test_chrome_stripped(self):
        pane = (
            "some context\n"
            "! ls\n"
            "⎿ file.txt\n"
            + "─" * 30
            + "\n"
            + "❯\n"
            + "─" * 30
            + "\n"
            + "  [Opus 4.6] Context: 34%\n"
        )
        result = extract_bash_output(pane, "ls")
        assert result is not None
        assert "file.txt" in result
        assert "Opus" not in result

    def test_prefix_match_long_command(self):
        pane = "! long_comma…\n⎿ output\n"
        result = extract_bash_output(pane, "long_command_that_gets_truncated")
        assert result is not None
        assert "output" in result

    def test_trailing_blank_lines_stripped(self):
        pane = "! echo hi\n⎿ hi\n\n\n"
        result = extract_bash_output(pane, "echo hi")
        assert result is not None
        assert not result.endswith("\n")


class TestHasChrome:
    def test_separator_near_bottom(self):
        from ccbot.terminal_parser import has_chrome

        pane = "\n".join(["output", "─" * 40, "❯ ", "─" * 40, "  status bar"])
        assert has_chrome(pane) is True

    def test_plain_shell_has_no_chrome(self):
        from ccbot.terminal_parser import has_chrome

        assert has_chrome("user@host:~$ ls\nfile.txt\nuser@host:~$ ") is False

    def test_short_or_far_separator_is_not_chrome(self):
        from ccbot.terminal_parser import has_chrome

        assert has_chrome("─" * 19) is False
        far = "\n".join(["─" * 40] + ["line"] * 11)
        assert has_chrome(far) is False

    def test_empty(self):
        from ccbot.terminal_parser import has_chrome

        assert has_chrome("") is False


class TestClaudeCode2_1_311Screens:
    """Real panes captured by `ccbot selfcheck` on Claude Code 2.1.311."""

    @staticmethod
    def _pane(name: str) -> str:
        from pathlib import Path

        return (
            Path(__file__).parent / "fixtures" / "panes" / "2.1.311" / name
        ).read_text()

    def test_usage_tab_without_colon_is_parsed(self):
        from ccbot.terminal_parser import parse_usage_output

        usage = parse_usage_output(self._pane("usage_api_billing.txt"))
        assert usage is not None
        assert "Session" in usage.parsed_lines
        assert any(line.startswith("Total cost:") for line in usage.parsed_lines)
        assert not any("Esc to" in line for line in usage.parsed_lines)

    def test_usage_tab_is_a_settings_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("usage_api_billing.txt"))
        assert content is not None
        assert content.name == "Settings"

    def test_model_picker_is_a_settings_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("model_picker.txt"))
        assert content is not None
        assert content.name == "Settings"
        assert "Select model" in content.content

    def test_idle_prompt_has_chrome_and_no_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content, has_chrome

        pane = self._pane("startup_prompt.txt")
        assert has_chrome(pane) is True
        assert extract_interactive_content(pane) is None

    def test_old_header_with_colon_still_parsed(self):
        from ccbot.terminal_parser import parse_usage_output

        pane = (
            "Settings: Status  Config  Usage (tab to cycle)\n  42% used\nEsc to cancel"
        )
        usage = parse_usage_output(pane)
        assert usage is not None
        assert usage.parsed_lines == ["42% used"]

    def test_status_line_above_tip_and_cut_notice_rows_w80(self):
        pane = self._pane("status_working_tip_cut_notice_w80.txt")
        assert parse_status_line(pane) == "Leavening… (1s · ↓ 2 tokens)"

    def test_turn_summary_is_not_a_status_w80(self):
        assert parse_status_line(self._pane("turn_done_w80.txt")) is None


class TestClaudeCode2_1_326Screens:
    """Real panes captured on Claude Code 2.1.326 (`ccbot selfcheck` and a probe)."""

    @staticmethod
    def _pane(name: str) -> str:
        from pathlib import Path

        return (
            Path(__file__).parent / "fixtures" / "panes" / "2.1.326" / name
        ).read_text()

    def test_usage_tab_is_parsed(self):
        from ccbot.terminal_parser import parse_usage_output

        usage = parse_usage_output(self._pane("usage_api_billing.txt"))
        assert usage is not None
        assert "Session" in usage.parsed_lines
        assert any(line.startswith("Estimated cost:") for line in usage.parsed_lines)
        assert not any("Esc to" in line for line in usage.parsed_lines)

    def test_usage_tab_is_a_settings_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("usage_api_billing.txt"))
        assert content is not None
        assert content.name == "Settings"

    def test_model_picker_is_a_settings_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("model_picker.txt"))
        assert content is not None
        assert content.name == "Settings"
        assert "Select model" in content.content

    def test_idle_prompt_has_chrome_and_no_dialog(self):
        from ccbot.terminal_parser import extract_interactive_content, has_chrome

        pane = self._pane("startup_prompt.txt")
        assert has_chrome(pane) is True
        assert extract_interactive_content(pane) is None

    def test_bash_permission_prompt(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("permission_bash.txt"))
        assert content is not None
        assert content.name == "PermissionPrompt"
        assert "Do you want to proceed?" in content.content
        assert "Esc to cancel" in content.content

    def test_ask_user_question(self):
        from ccbot.terminal_parser import extract_interactive_content

        content = extract_interactive_content(self._pane("ask_user_question.txt"))
        assert content is not None
        assert content.name == "AskUserQuestion"
        assert "Pick a color" in content.content
        assert "Enter to select" in content.content

    def test_plan_approval_is_an_interactive_ui(self):
        from ccbot.terminal_parser import extract_interactive_content

        assert extract_interactive_content(self._pane("exit_plan_mode.txt")) is not None

    def test_status_line_above_notice_row(self):
        pane = self._pane("status_working_notice.txt")
        assert parse_status_line(pane) == "Befuddling…"

    def test_status_line_above_tip_and_notice_rows(self):
        pane = self._pane("status_working_tip_notice.txt")
        assert parse_status_line(pane) == "Brewing…"

    def test_status_line_above_tip_and_cut_notice_rows_w80(self):
        pane = self._pane("status_working_tip_cut_notice_w80.txt")
        assert parse_status_line(pane) == "Wrangling…"

    def test_ascii_spinner_frame_w80(self):
        pane = self._pane("status_ascii_spinner_w80.txt")
        assert parse_status_line(pane) == "Wrangling…"

    def test_streaming_reply_reports_busy_w80(self):
        pane = self._pane("status_streaming_busy_footer_w80.txt")
        assert parse_status_line(pane) == BUSY_STATUS

    def test_turn_summary_is_not_a_status_w80(self):
        assert parse_status_line(self._pane("turn_done_w80.txt")) is None
