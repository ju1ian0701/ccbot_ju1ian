"""Tests for the Claude Code folder trust dialog (TrustFolder).

Covers parser detection and selection reading, the two-button keyboard, and
the aq:trust / aq:decl handler (Enter is sent only when "Yes" is highlighted).
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from ccbot.handlers.callback_data import (
    CB_ASK_DECLINE,
    CB_ASK_REFRESH,
    CB_ASK_TRUST,
)
from ccbot.handlers.callback_interactive import _ASK_ACTIONS, _handle_trust
from ccbot.handlers.interactive_ui import _build_interactive_keyboard
from ccbot.terminal_parser import (
    extract_interactive_content,
    is_interactive_ui,
    trust_dialog_selection,
)

FIXTURES = Path(__file__).parent / "fixtures" / "panes" / "2.1.326"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


TRUST_FIXTURES = ["trust_folder_w80.txt", "trust_folder_w50.txt"]


def _as_yes(pane: str) -> str:
    """Same dialog with the highlight moved to "Yes, I trust this folder"."""
    return pane.replace("❯ No, exit", "  No, exit").replace(
        "  Yes, I trust this folder", "❯ Yes, I trust this folder"
    )


# ── Parser ───────────────────────────────────────────────────────────────


class TestTrustFolderParser:
    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    def test_extracts_trust_folder(self, name: str):
        result = extract_interactive_content(_load(name))
        assert result is not None
        assert result.name == "TrustFolder"
        assert result.content.lstrip().startswith("Accessing workspace:")
        assert (
            result.content.rstrip()
            .splitlines()[-1]
            .lstrip()
            .startswith("Enter to confirm")
        )
        assert "Yes, I trust this folder" in result.content
        assert "No, exit" in result.content

    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    def test_is_interactive(self, name: str):
        assert is_interactive_ui(_load(name)) is True

    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    def test_selection_defaults_to_no(self, name: str):
        assert trust_dialog_selection(_load(name)) == "no"

    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    def test_selection_yes_when_highlighted(self, name: str):
        assert trust_dialog_selection(_as_yes(_load(name))) == "yes"

    def test_selection_none_on_ordinary_screen(self):
        pane = _load("startup_prompt.txt")
        assert trust_dialog_selection(pane) is None

    def test_selection_none_on_empty(self):
        assert trust_dialog_selection("") is None

    @pytest.mark.parametrize(
        "name",
        sorted(
            p.name
            for p in FIXTURES.glob("*.txt")
            if not p.name.startswith("trust_folder")
        ),
    )
    def test_other_fixtures_not_trust_folder(self, name: str):
        result = extract_interactive_content(_load(name))
        assert result is None or result.name != "TrustFolder"


# ── Keyboard ─────────────────────────────────────────────────────────────


class TestTrustFolderKeyboard:
    def test_two_action_buttons_and_refresh(self):
        keyboard = _build_interactive_keyboard("@5", ui_name="TrustFolder")
        rows = keyboard.inline_keyboard
        assert len(rows) == 2
        assert [b.callback_data for b in rows[0]] == [
            f"{CB_ASK_TRUST}@5",
            f"{CB_ASK_DECLINE}@5",
        ]
        assert [b.text for b in rows[0]] == ["✅ Доверять", "🚪 Выйти"]
        assert [b.callback_data for b in rows[1]] == [f"{CB_ASK_REFRESH}@5"]

    def test_no_enter_or_arrow_buttons(self):
        keyboard = _build_interactive_keyboard("@5", ui_name="TrustFolder")
        data = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        assert not any(str(d).startswith("aq:enter:") for d in data)
        assert not any(str(d).startswith("aq:up:") for d in data)
        assert not any(str(d).startswith("aq:down:") for d in data)


# ── Handler ──────────────────────────────────────────────────────────────


def _mock_tmux(panes: list[str | None]) -> MagicMock:
    tmux = MagicMock()
    window = MagicMock()
    window.window_id = "@5"
    tmux.find_window_by_id = AsyncMock(return_value=window)
    tmux.capture_pane = AsyncMock(side_effect=panes)
    tmux.send_keys = AsyncMock(return_value=True)
    return tmux


def _query() -> MagicMock:
    query = MagicMock()
    query.answer = AsyncMock()
    return query


@pytest.fixture
def _no_sleep():
    with patch(
        "ccbot.handlers.callback_interactive.asyncio.sleep", new_callable=AsyncMock
    ):
        yield


@pytest.mark.usefixtures("_no_sleep")
class TestTrustHandler:
    def test_trust_routes_through_table(self):
        assert CB_ASK_TRUST in _ASK_ACTIONS
        assert CB_ASK_DECLINE in _ASK_ACTIONS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    async def test_down_then_enter(self, name: str):
        no_pane = _load(name)
        yes_pane = _as_yes(no_pane)
        tmux = _mock_tmux([no_pane, yes_pane, yes_pane])
        query = _query()
        bot = AsyncMock()
        user = MagicMock(id=1)

        with (
            patch("ccbot.handlers.callback_interactive.tmux_manager", tmux),
            patch(
                "ccbot.handlers.callback_interactive.handle_interactive_ui",
                new_callable=AsyncMock,
            ) as mock_handle,
        ):
            await _handle_trust(bot, user, query, "@5", None)

        assert tmux.send_keys.call_args_list == [
            call("@5", "Down", enter=False, literal=False),
            call("@5", "Enter", enter=False, literal=False),
        ]
        mock_handle.assert_awaited_once()
        query.answer.assert_awaited_once_with("✅ Доверено")

    @pytest.mark.asyncio
    async def test_no_enter_when_dialog_gone(self):
        tmux = _mock_tmux([None])
        query = _query()

        with patch("ccbot.handlers.callback_interactive.tmux_manager", tmux):
            await _handle_trust(AsyncMock(), MagicMock(id=1), query, "@5", None)

        tmux.send_keys.assert_not_called()
        query.answer.assert_awaited_once_with("Диалог уже закрыт")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", TRUST_FIXTURES)
    async def test_no_enter_when_yes_never_reached(self, name: str):
        no_pane = _load(name)
        # 3 attempts see "no", then the final check still sees "no".
        tmux = _mock_tmux([no_pane, no_pane, no_pane, no_pane])
        query = _query()

        with patch("ccbot.handlers.callback_interactive.tmux_manager", tmux):
            await _handle_trust(AsyncMock(), MagicMock(id=1), query, "@5", None)

        keys = [c.args[1] for c in tmux.send_keys.call_args_list]
        assert "Enter" not in keys
        assert keys == ["Down", "Down", "Down"]
        query.answer.assert_awaited_once_with("Не удалось выбрать Yes, нажмите 🔄")

    @pytest.mark.asyncio
    async def test_no_enter_when_selection_becomes_unknown(self):
        no_pane = _load("trust_folder_w80.txt")
        tmux = _mock_tmux([no_pane, None])
        query = _query()

        with patch("ccbot.handlers.callback_interactive.tmux_manager", tmux):
            await _handle_trust(AsyncMock(), MagicMock(id=1), query, "@5", None)

        keys = [c.args[1] for c in tmux.send_keys.call_args_list]
        assert "Enter" not in keys
        query.answer.assert_awaited_once()


def test_declined_dialog_left_on_screen_is_not_interactive():
    """After "No" Claude Code exits and the dialog stays above the shell prompt."""
    pane = _load("trust_folder_declined.txt")
    assert "Quick safety check" in pane
    assert extract_interactive_content(pane) is None
    assert trust_dialog_selection(pane) is None
