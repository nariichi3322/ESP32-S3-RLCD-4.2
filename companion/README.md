# Codex / Claude Usage Windows Companion

> **Language:** English (current) · [繁體中文](README_zh_TW.md)

This Windows-only companion sends AI usage to the display's **Codex**,
**Claude** and **Gemini** pages over one encrypted BLE link:

- **Codex**: starts the local `codex app-server`, reads real account rate
  limits and UTC daily usage, and reconciles active rollouts.
- **Claude Code**: 5-hour / 7-day rate limits, today's and 7-day token totals,
  and the number of running sessions.
- **Gemini** (optional): the quota reported by the Antigravity CLI, see
  [Gemini / Antigravity](#gemini--antigravity).

None of them is required: without Codex the companion still sends the rest, and
without Claude Code setup the Claude page shows `--`. It has no device-command
channel and never copies any login credentials to the ESP32.

## Requirements

- Windows 10/11 with Bluetooth LE enabled.
- Python **3.10+** ([python.org](https://www.python.org/), tick "Add python.exe
  to PATH").
- Display firmware with the Claude page (older firmware has no Claude
  characteristic; the companion then sends Codex only).
- For Codex: an authenticated Codex CLI or the OpenAI ChatGPT/Codex VS Code
  extension. Override binary discovery with `CODEX_BIN` when needed.
- For Claude: Claude Code (CLI or VS Code extension) signed in. Rate limits are
  reported only for **Pro/Max** subscriptions; token totals work for any login.

## Quick start on a new PC

Run every command from the repository root in a normal, **non-elevated**
PowerShell.

1. **Get the code.** Keep the folder where it is afterwards: the installers
   write absolute paths into your settings (moving it means re-running step 4).

   ```powershell
   git clone https://github.com/nariichi3322/ESP32-S3-RLCD-4.2.git
   cd ESP32-S3-RLCD-4.2
   ```

2. **Create the environment and check the data** (no Bluetooth needed):

   ```powershell
   powershell -ExecutionPolicy Bypass -File companion\run.ps1 --once
   ```

   The first run creates `companion\.venv` and installs `bleak`. It prints one
   v3 JSON line for Codex (when available) and one for Claude. With the
   Antigravity CLI installed, two Gemini lines follow (Gemini models and
   third-party models); add `--no-gemini` to leave them out.

3. **Pair once.** Switch the display to the **Codex, Claude or Gemini page**;
   Bluetooth only runs on those three pages. Then:

   ```powershell
   powershell -ExecutionPolicy Bypass -File companion\run.ps1
   ```

   Enter the six-digit passkey shown on the display in the Windows dialog. When
   the log shows `Codex Display LINKED`, press `Ctrl+C`: only one companion can
   run at a time, and step 5 starts its own.

4. **Install the Claude Code integration** (skip if you do not use Claude):

   ```powershell
   companion\.venv\Scripts\python.exe companion\install_claude.py
   ```

   Restart VS Code / Claude Code afterwards so the new hooks and mod load.
   Codex users may also install the Codex hooks (see
   [Codex lifecycle hook](#codex-lifecycle-hook-and-local-token-estimate)):

   ```powershell
   companion\.venv\Scripts\python.exe companion\install_hook.py
   ```

5. **Start automatically at logon:**

   ```powershell
   powershell -ExecutionPolicy Bypass -File companion\install_windows_task.ps1
   powershell -ExecutionPolicy Bypass -File companion\install_windows_task.ps1 -Status
   ```

6. **Check it.** The log is `%LOCALAPPDATA%\CodexUsageDisplay\companion.log`.
   After Claude Code answers one message,
   `%LOCALAPPDATA%\CodexUsageDisplay\claude-rate-limits.json` appears and keeps
   updating; the Claude page shows the remaining percentages within about
   15 seconds.

Uninstall everything with:

```powershell
powershell -ExecutionPolicy Bypass -File companion\install_windows_task.ps1 -Uninstall
companion\.venv\Scripts\python.exe companion\install_claude.py --uninstall
companion\.venv\Scripts\python.exe companion\install_hook.py --uninstall
```

## Pairing and BLE behaviour

`--once` prints the actual v3 JSON without BLE; the firmware also accepts
legacy v1/v2 payloads. A snapshot is sent immediately after connection, every
15 seconds as a heartbeat, and immediately after lifecycle state changes. Full
app-server metrics refresh every 60 seconds while the display is linked.

Codex queries run in the background and never hold back the other data. If the
first query fails it is retried every 30 seconds; Claude and Gemini are sent
meanwhile, and Codex follows as soon as it answers. A later failure keeps the
last good Codex data.

At startup the companion waits for the Codex app-server before it opens the
Bluetooth link, for up to about 2.5 minutes if the app-server does not respond.
If it still cannot start, the companion sends the other data and tries again
5 minutes after each failed attempt. Once Codex has started
and answered its first query, the Bluetooth link reconnects once and Codex data
follows.

Claude transcripts are also scanned in the background, at least 60 seconds
apart. Sends always use the last token totals, so a slow scan never delays an
update. The first scan after startup reads every file changed in the last 8
days; later scans read only what was appended. Once the app-server is ready, the companion connects as soon as either
Codex or Claude has data; Claude status is not sent before the first scan ends.

While the display cannot be found, the retry delay doubles from 1 second up to
60 seconds. When it is found but the connection fails or drops, the companion
scans again after a fixed 1 second. After the first round of data, a single write
timeout (10 seconds) keeps the connection; it reconnects when a Codex or Claude status
write times out and that makes 3 timeouts in a row.

All data shares one service and one pairing, with one characteristic each for
Codex, Claude and Claude detail, and two for Gemini. Claude detail is a fixed
104-byte binary frame; the rest are v3 JSON. Characteristics other than Codex are
skipped when the firmware lacks them.

If pairing must be replaced, use the display's local system setting
`清除配對` (or `清除配对` in Simplified Chinese), remove stale Windows Bluetooth
entries if present, and pair again. BLE initialization failure does not affect
the clock or Wi-Fi pages.

If scanning fails, verify Bluetooth is enabled in Windows Settings, remove any
stale `Codex Display` device, and confirm organization privacy policy permits
Bluetooth access for desktop applications. Windows does not expose a separate
per-terminal Bluetooth permission prompt like macOS.

## Codex lifecycle hook and local token estimate

```powershell
python companion\install_hook.py
python .codex\hooks\codex_display_event.py --bootstrap
```

The idempotent installer preserves unrelated entries in
`%USERPROFILE%\.codex\hooks.json`. `UserPromptSubmit` and `Stop` append only
session/turn/path metadata to
`%LOCALAPPDATA%\CodexUsageDisplay\hook-events.jsonl`; prompt and response text
are never copied. `Stop` incrementally reads token-count records from the
referenced rollout and atomically maintains `local-usage.json`. The local value
is displayed with `~` only while the official UTC daily bucket is unavailable.
The queue rotates at 1 MiB and keeps one archive.

Uninstall hooks:

```powershell
python companion\install_hook.py --uninstall
```

## Claude Code integration

`install_claude.py` edits `%USERPROFILE%\.claude\settings.json` (or
`%CLAUDE_CONFIG_DIR%`), writes a timestamped `settings.json.bak-*` first, and
preserves unrelated settings. It installs three things:

- **`statusLine`** → `claude_display_event.py --statusline`, which stores the
  rate limits when Claude Code runs in a terminal. A previous statusLine keeps
  running (chained) and is restored exactly on uninstall.
- **`rlcd-usage-bridge` mod** (`companion\rlcd-usage-bridge`, registered as the
  local marketplace `rlcd-local`). The VS Code extension never runs
  `statusLine`; this mod writes the same rate-limit file from each session's own
  measurement in the terminal, desktop and VS Code alike. It uses Claude Code's
  early-access plugin API, so a Claude Code update may require adapting it.
- **`UserPromptSubmit` / `Stop` / `SessionEnd` hooks**, which track running
  sessions.

The mod checks the detail cache at session start and every five minutes while
the session runs. After a successful fetch it waits at least 15 minutes before
fetching again. On HTTP 429 it honors a positive `Retry-After` in seconds, or
waits 10 minutes if absent or invalid; other failures wait 15 minutes. Checks
occur on the five-minute schedule, so a retry may happen later than its deadline.
Failures retain the last successful response. The raw response is stored in
`%LOCALAPPDATA%\CodexUsageDisplay\claude-usage-detail.json`; the companion only
reads this local file and sends the detail on a separate BLE characteristic
when supported by the firmware. The newer source also supplies the 5-hour and
7-day windows.

To decode the current detail frame without connecting to Bluetooth or starting
Codex, run:

```powershell
powershell -ExecutionPolicy Bypass -File companion\run.ps1 --print-claude-detail
```

Stored under `%LOCALAPPDATA%\CodexUsageDisplay`: `claude-rate-limits.json`
(5-hour and 7-day used percentage and reset time) and `claude-sessions.json`
(session ids and timestamps of running turns; never prompt text). Rate limits
appear only after the first API response of a Claude Code session; without them
the display shows the window as unavailable. Token totals are summed from
`projects/**/*.jsonl` transcripts (input + output + cache creation + cache
read, deduplicated per message, local calendar day and last 7 local days). A
session counts as running for at most 6 hours.

## Start automatically at logon

The per-user Scheduled Task created by `install_windows_task.ps1` runs hidden
through `pythonw.exe`, starts at logon with normal priority, may run on battery, and writes a rotating 1 MiB log under `%LOCALAPPDATA%\CodexUsageDisplay`. It
only runs the companion; the Claude/Codex integrations are installed separately
(step 4 above).

Tasks installed by older versions run below normal priority, which slows
Bluetooth updates when the CPU is busy. After updating, run
`install_windows_task.ps1` once more to apply the new setting.

The task is configured to restart on failure every minute, up to 10 times, but
whether that covers the companion itself exiting with an error (for example when
the Codex app-server dies) has not been verified. If the display stops getting
data, look for `Companion exited unexpectedly` at the end of the log, then start
it again:

```powershell
Start-ScheduledTask -TaskName CodexUsageDisplay
```

## Tests

```powershell
python -m unittest discover -s companion\tests -v
```

The Codex app-server interface, rollout format and Claude Code transcript
format are local integration points, not long-term public APIs; an update may
require parser adaptation.

## Gemini / Antigravity

Install and sign in to the Antigravity CLI to enable Gemini quota. The companion
runs only the read-only `agy -p "/usage" --output-format json` command, which
Antigravity's terms allow as headless use. It polls at most every 15 minutes and
only while the display is linked and its firmware has the Gemini page; `--once`
queries it once without a link. Use `--no-gemini` to disable this feature.
