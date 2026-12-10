"""Terminal output parser — detects Claude Code UI elements in pane text.

Parses captured tmux pane content to detect:
  - Interactive UIs (AskUserQuestion, ExitPlanMode, Permission Prompt,
    RestoreCheckpoint, LoginMethod, TrustFolder) via regex-based UIPattern
    matching with top/bottom delimiters.
  - Login flow screens (sign-in URL, code prompt).
  - Status line (spinner characters + working text, or the footer's busy hint).

All Claude Code text patterns live here. To support a new UI type or
a changed Claude Code version, edit UI_PATTERNS / STATUS_SPINNERS.

Key functions: is_interactive_ui(), extract_interactive_content(),
parse_login_url(), is_login_code_prompt(), parse_status_line(), has_chrome(),
strip_pane_chrome(), extract_bash_output(), trust_dialog_selection().
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

# Newest Claude Code version these patterns were verified against. Bump it after
# running the self-check (/health, startup warning) on a new version.
TESTED_CLAUDE_CODE = "2.1.326"


@dataclass
class InteractiveUIContent:
    """Content extracted from an interactive UI."""

    content: str  # The extracted display content
    name: str = ""  # Pattern name that matched (e.g. "AskUserQuestion")


@dataclass(frozen=True)
class UIPattern:
    """A text-marker pair that delimits an interactive UI region.

    Extraction scans lines top-down: the first line matching any `top` pattern
    marks the start, the first subsequent line matching any `bottom` pattern
    marks the end.  Both boundary lines are included in the extracted content.

    ``top`` and ``bottom`` are tuples of compiled regexes — any single match
    is sufficient.  This accommodates wording changes across Claude Code
    versions (e.g. a reworded confirmation prompt).
    """

    name: str  # Descriptive label (not used programmatically)
    top: tuple[re.Pattern[str], ...]
    bottom: tuple[re.Pattern[str], ...]
    min_gap: int = 2  # minimum lines between top and bottom (inclusive)


# ── UI pattern definitions (order matters — first match wins) ────────────

UI_PATTERNS: list[UIPattern] = [
    UIPattern(
        name="ExitPlanMode",
        top=(
            re.compile(r"^\s*Would you like to proceed\?"),
            # v2.1.29+: longer prefix that may wrap across lines
            re.compile(r"^\s*Claude has written up a plan"),
        ),
        bottom=(
            re.compile(r"^\s*ctrl-g to edit in "),
            re.compile(r"^\s*Esc to (cancel|exit)"),
        ),
    ),
    UIPattern(
        name="AskUserQuestion",
        top=(re.compile(r"^\s*←\s+[☐✔☒]"),),  # Multi-tab: no bottom needed
        bottom=(),
        min_gap=1,
    ),
    UIPattern(
        name="AskUserQuestion",
        top=(re.compile(r"^\s*[☐✔☒]"),),  # Single-tab: bottom required
        bottom=(re.compile(r"^\s*Enter to select"),),
        min_gap=1,
    ),
    UIPattern(
        name="PermissionPrompt",
        top=(
            re.compile(r"^\s*Do you want to proceed\?"),
            re.compile(r"^\s*Do you want to make this edit"),
            re.compile(r"^\s*Do you want to create \S"),
            re.compile(r"^\s*Do you want to delete \S"),
        ),
        bottom=(re.compile(r"^\s*Esc to cancel"),),
    ),
    UIPattern(
        # Permission menu with numbered choices (no "Esc to cancel" line)
        name="PermissionPrompt",
        top=(re.compile(r"^\s*❯\s*1\.\s*Yes"),),
        bottom=(),
        min_gap=2,
    ),
    UIPattern(
        # Bash command approval
        name="BashApproval",
        top=(
            re.compile(r"^\s*Bash command\s*$"),
            re.compile(r"^\s*This command requires approval"),
        ),
        bottom=(re.compile(r"^\s*Esc to cancel"),),
    ),
    UIPattern(
        name="RestoreCheckpoint",
        top=(re.compile(r"^\s*Restore the code"),),
        bottom=(re.compile(r"^\s*Enter to continue"),),
    ),
    UIPattern(
        name="Settings",
        top=(
            re.compile(r"^\s*Settings:.*tab to cycle"),
            # v2.1.311: tab row without colon — "Settings  Status   Config   Usage   Stats"
            re.compile(r"^\s*Settings\s+Status\s+Config\b"),
            re.compile(r"^\s*Select model"),
        ),
        bottom=(
            re.compile(r"Esc to cancel"),
            re.compile(r"Esc to exit"),
            re.compile(r"Enter to confirm"),
            re.compile(r"^\s*Type to filter"),
        ),
    ),
    UIPattern(
        # /login: authentication method picker
        name="LoginMethod",
        top=(re.compile(r"^\s*Select login method:"),),
        bottom=(),
        min_gap=1,
    ),
    UIPattern(
        # Folder trust dialog shown before the first run in a directory
        name="TrustFolder",
        top=(
            re.compile(r"^\s*Accessing workspace:"),
            re.compile(r"^\s*Quick safety check"),
        ),
        bottom=(re.compile(r"^\s*Enter to confirm"),),
    ),
]


# ── Post-processing ──────────────────────────────────────────────────────

_RE_LONG_DASH = re.compile(r"^─{5,}$")


def _shorten_separators(text: str) -> str:
    """Replace lines of 5+ ─ characters with exactly ─────."""
    return "\n".join(
        "─────" if _RE_LONG_DASH.match(line) else line for line in text.split("\n")
    )


# ── Core extraction ──────────────────────────────────────────────────────


def _try_extract(lines: list[str], pattern: UIPattern) -> InteractiveUIContent | None:
    """Try to extract content matching a single UI pattern.

    When ``pattern.bottom`` is empty, the region extends from the top marker
    to the last non-empty line (used for multi-tab AskUserQuestion where the
    bottom delimiter varies by tab).
    """
    top_idx: int | None = None
    bottom_idx: int | None = None

    for i, line in enumerate(lines):
        if top_idx is None:
            if any(p.search(line) for p in pattern.top):
                top_idx = i
        elif pattern.bottom and any(p.search(line) for p in pattern.bottom):
            bottom_idx = i
            break

    if top_idx is None:
        return None

    # No bottom patterns → use last non-empty line as boundary
    if not pattern.bottom:
        for i in range(len(lines) - 1, top_idx, -1):
            if lines[i].strip():
                bottom_idx = i
                break

    if bottom_idx is None or bottom_idx - top_idx < pattern.min_gap:
        return None

    content = "\n".join(lines[top_idx : bottom_idx + 1]).rstrip()
    return InteractiveUIContent(content=_shorten_separators(content), name=pattern.name)


# ── Public API ───────────────────────────────────────────────────────────


_RE_TRUST_FOOTER = re.compile(r"^\s*Enter to confirm")


def extract_interactive_content(pane_text: str) -> InteractiveUIContent | None:
    """Extract content from an interactive UI in terminal output.

    Tries each UI pattern in declaration order; first match wins.
    Returns None if no recognizable interactive UI is found.
    """
    if not pane_text:
        return None

    lines = pane_text.strip().split("\n")
    for pattern in UI_PATTERNS:
        result = _try_extract(lines, pattern)
        if result:
            if result.name == "TrustFolder" and not _RE_TRUST_FOOTER.match(lines[-1]):
                # Claude Code exits without clearing the screen after "No",
                # so the dialog stays above the shell prompt: it is stale.
                continue
            return result
    return None


def is_interactive_ui(pane_text: str) -> bool:
    """Check if terminal currently shows an interactive UI."""
    return extract_interactive_content(pane_text) is not None


# ── Folder trust dialog ──────────────────────────────────────────────────

_RE_SELECTED_OPTION = re.compile(r"^\s*❯\s*(.+)")


def trust_dialog_selection(pane_text: str) -> str | None:
    """Return the option highlighted by ❯ in the folder trust dialog.

    "no" for "No, exit", "yes" for "Yes, I trust this folder", None when the
    highlighted line is neither (including when no dialog is shown).
    """
    if not pane_text or not pane_text.strip():
        return None
    if not _RE_TRUST_FOOTER.match(pane_text.strip().split("\n")[-1]):
        return None  # dialog left on screen after Claude Code exited
    for line in pane_text.split("\n"):
        m = _RE_SELECTED_OPTION.match(line)
        if not m:
            continue
        option = m.group(1)
        if "No, exit" in option:
            return "no"
        if "Yes, I trust" in option:
            return "yes"
        return None
    return None


# ── Login flow ───────────────────────────────────────────────────────────

# Hosts a sign-in URL may point to; anything else is rejected.
LOGIN_URL_HOSTS = frozenset(
    {"claude.com", "claude.ai", "platform.claude.com", "console.anthropic.com"}
)

_LOGIN_URL_MARKER = "Use the url below to sign in"
_RE_HTTPS_URL = re.compile(r"^https://\S+$")


def parse_login_url(pane_text: str) -> str | None:
    """Extract the sign-in URL shown by Claude Code's /login URL screen.

    The TUI hard-wraps the URL into several lines with no leading whitespace.
    Pieces are collected after the marker line (skipping blank lines) until the
    next blank line or a line containing inner whitespace, then joined.
    Returns None unless the result is an https URL on an allowed login host.
    """
    if not pane_text:
        return None

    lines = pane_text.split("\n")
    marker_idx = next(
        (i for i, line in enumerate(lines) if _LOGIN_URL_MARKER in line), None
    )
    if marker_idx is None:
        return None

    i = marker_idx + 1
    while i < len(lines) and not lines[i].strip():
        i += 1

    pieces: list[str] = []
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or any(c.isspace() for c in stripped):
            break
        pieces.append(stripped)
        i += 1

    if not pieces:
        return None

    url = "".join(pieces)
    if not _RE_HTTPS_URL.match(url):
        return None
    if urlsplit(url).hostname not in LOGIN_URL_HOSTS:
        return None
    return url


def is_login_code_prompt(pane_text: str) -> bool:
    """True if the pane shows the /login "Paste code here if prompted" prompt."""
    return any(
        line.strip().startswith("Paste code here if prompted")
        for line in pane_text.split("\n")
    )


# ── Status line parsing ─────────────────────────────────────────────────

# Spinner characters Claude Code uses in its status line
STATUS_SPINNERS = frozenset(["·", "✻", "✽", "✶", "✳", "✢"])

# Some terminals draw one spinner frame as a plain asterisk. It is accepted only
# in column 0 of a line that has an ellipsis, so "* item" bullets never match.
_ASCII_SPINNER = "*"

# Chrome separator: a line made only of ``─``, at least this long, looked for
# in the last _CHROME_SEARCH_LINES lines of the pane.
_CHROME_MIN_WIDTH = 20
_CHROME_SEARCH_LINES = 10

# Rows that may sit between the status line and the separator: a tip under the
# spinner ("  ⎿  Tip: ...") and a notice ("◐ medium · /effort", tmux hints;
# right-aligned, or cut to the pane width in narrow panes).
_MAX_SERVICE_ROWS = 2

# "Cooked for 3s · done 2:38 PM": the summary Claude Code leaves when a turn ends.
_RE_TURN_SUMMARY = re.compile(r"^\S+ for \d+[smh]\b")

# Footer hint shown (Claude Code 2.1.326+) for as long as a turn is running,
# also while the reply streams and the spinner row is hidden.
_BUSY_FOOTER_HINT = "esc to interrupt"
# Status reported when only the footer hint shows that Claude is working.
BUSY_STATUS = "Working…"


def _is_chrome_separator(line: str) -> bool:
    """True for a line made only of ``─``, at least _CHROME_MIN_WIDTH long."""
    stripped = line.strip()
    return len(stripped) >= _CHROME_MIN_WIDTH and all(c == "─" for c in stripped)


def _find_chrome_index(lines: list[str]) -> int | None:
    """Index of the topmost chrome separator near the bottom of the pane."""
    search_start = max(0, len(lines) - _CHROME_SEARCH_LINES)
    for i in range(search_start, len(lines)):
        if _is_chrome_separator(lines[i]):
            return i
    return None


def has_chrome(pane_text: str) -> bool:
    """True if the pane shows Claude Code's bottom chrome (prompt separator).

    Independent of spinner/status parsing: tells "Claude's TUI is on screen"
    apart from a plain shell or an unrecognized layout.
    """
    if not pane_text:
        return False
    return _find_chrome_index(pane_text.split("\n")) is not None


def _footer_is_busy(lines: list[str], chrome_idx: int) -> bool:
    """True if the footer under the prompt box carries the busy hint.

    Only rows below the last separator are checked, so the hint typed into the
    prompt or printed in Claude's output does not count.
    """
    last_separator = chrome_idx
    for i in range(len(lines) - 1, chrome_idx, -1):
        if _is_chrome_separator(lines[i]):
            last_separator = i
            break
    return any(_BUSY_FOOTER_HINT in line for line in lines[last_separator + 1 :])


def parse_status_line(pane_text: str) -> str | None:
    """Extract Claude Code's working status from terminal output.

    The status line (spinner + working text) sits just above the chrome
    separator (a full line of ``─`` characters), with at most a tip row and
    a notice row in between.  We locate the separator first and look only at
    the few lines above it — this avoids false positives from ``·`` bullets
    in Claude's regular output.  The summary left when a turn ends
    ("Cooked for 3s · done") is not a status.

    When no status line is on screen (it is hidden while a reply streams)
    but the footer still shows the busy hint, BUSY_STATUS is returned.

    Returns the status text, or None if Claude is not working.
    """
    if not pane_text:
        return None

    lines = pane_text.split("\n")

    # Find the chrome separator: topmost ──── line in the last 10 lines
    chrome_idx = _find_chrome_index(lines)
    if chrome_idx is None:
        return None  # No chrome visible — can't determine status

    # Check lines just above the separator (skip blanks, up to 4 lines)
    skipped_rows = 0
    for i in range(chrome_idx - 1, max(chrome_idx - 5, -1), -1):
        raw = lines[i]
        line = raw.strip()
        if not line:
            continue
        if skipped_rows == 0 and line[0] in STATUS_SPINNERS:
            # Directly above the separator: the status line or the turn summary
            text = line[1:].strip()
            if "…" not in text and _RE_TURN_SUMMARY.match(text):
                break
            return text
        # Anywhere else it must look exactly like a status line: spinner in
        # column 0 and an ellipsis after the verb.
        if (raw[0] in STATUS_SPINNERS or raw[0] == _ASCII_SPINNER) and "…" in raw:
            return raw[1:].strip()
        if skipped_rows == _MAX_SERVICE_ROWS:
            break
        skipped_rows += 1

    if _footer_is_busy(lines, chrome_idx):
        return BUSY_STATUS
    return None


# ── Pane chrome stripping & bash output extraction ─────────────────────


def strip_pane_chrome(lines: list[str]) -> list[str]:
    """Strip Claude Code's bottom chrome (prompt area + status bar).

    The bottom of the pane looks like::

        ────────────────────────  (separator)
        ❯                        (prompt)
        ────────────────────────  (separator)
          [Opus 4.6] Context: 34%
          ⏵⏵ bypass permissions…

    This function finds the topmost ``────`` separator in the last 10 lines
    and strips everything from there down.
    """
    chrome_idx = _find_chrome_index(lines)
    return lines if chrome_idx is None else lines[:chrome_idx]


def extract_bash_output(pane_text: str, command: str) -> str | None:
    """Extract ``!`` command output from a captured tmux pane.

    Searches from the bottom for the ``! <command>`` echo line, then
    returns that line and everything below it (including the ``⎿`` output).
    Returns *None* if the command echo wasn't found.
    """
    lines = strip_pane_chrome(pane_text.splitlines())

    # Find the last "! <command>" echo line (search from bottom).
    # Match on the first 10 chars of the command in case the line is truncated.
    cmd_idx: int | None = None
    match_prefix = command[:10]
    for i in range(len(lines) - 1, -1, -1):
        stripped = lines[i].strip()
        if stripped.startswith(f"! {match_prefix}") or stripped.startswith(
            f"!{match_prefix}"
        ):
            cmd_idx = i
            break

    if cmd_idx is None:
        return None

    # Include the command echo line and everything after it
    raw_output = lines[cmd_idx:]

    # Strip trailing empty lines
    while raw_output and not raw_output[-1].strip():
        raw_output.pop()

    if not raw_output:
        return None

    return "\n".join(raw_output).strip()


# ── Usage modal parsing ──────────────────────────────────────────────────────────


@dataclass
class UsageInfo:
    """Parsed output from Claude Code's /usage modal."""

    raw_text: str  # Full captured pane text
    parsed_lines: list[str]  # Cleaned content lines from the modal


_RE_USAGE_HEADER = re.compile(r"^Settings:?\s.*\bUsage\b")


def parse_usage_output(pane_text: str) -> UsageInfo | None:
    """Extract usage information from Claude Code's /usage settings tab.

    The /usage modal shows a Settings overlay with a "Usage" tab containing
    progress bars and reset times.  This parser looks for the Settings header
    line, then collects all content until "Esc to cancel".

    Returns UsageInfo with cleaned lines, or None if not detected.
    """
    if not pane_text:
        return None

    lines = pane_text.strip().split("\n")

    # Find the Settings header that indicates we're in the usage modal
    start_idx: int | None = None
    end_idx: int | None = None

    for i, line in enumerate(lines):
        stripped = line.strip()
        if start_idx is None:
            # The usage tab header line ("Settings: … Usage …"; v2.1.311 has
            # no colon: "Settings  Status   Config   Usage   Stats")
            if _RE_USAGE_HEADER.match(stripped):
                start_idx = i + 1  # skip the header itself
        else:
            if stripped.startswith("Esc to"):
                end_idx = i
                break

    if start_idx is None:
        return None
    if end_idx is None:
        end_idx = len(lines)

    # Collect content lines, stripping progress bar characters and whitespace
    cleaned: list[str] = []
    for line in lines[start_idx:end_idx]:
        # Strip the line but preserve meaningful content
        stripped = line.strip()
        if not stripped:
            continue
        # Remove progress bar block characters but keep the rest
        # Progress bars are like: █████▋   38% used
        # Strip leading block chars, keep the percentage
        stripped = re.sub(r"^[\u2580-\u259f\s]+", "", stripped).strip()
        if stripped:
            cleaned.append(stripped)

    if cleaned:
        return UsageInfo(raw_text=pane_text, parsed_lines=cleaned)

    return None
