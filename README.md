<p align="center">
  <img src="docs/images/icon.png" width="128" height="128" alt="Agent Monitor icon">
</p>

<h1 align="center">Agent Monitor</h1>

<p align="center">
  <img alt="macOS 14+" src="https://img.shields.io/badge/macOS-14%2B-black?logo=apple">
  <img alt="Universal" src="https://img.shields.io/badge/Apple%20Silicon%20%2B%20Intel-universal-black">
  <img alt="Swift" src="https://img.shields.io/badge/Swift-5.10%2B-F05138?logo=swift&logoColor=white">
  <img alt="License: GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-blue">
</p>

<p align="center">
  <b>See which of your coding agents needs you, right from the menu bar.</b><br>
  One tinted icon per live <b>Claude Code</b>, <b>Codex</b>, and <b>Copilot CLI</b> session. Hover for details, click to jump to its terminal.
</p>

<table>
  <tr>
    <td width="33%"><img src="docs/images/card-needs-you.png" alt="Hover card of a Claude Code session that needs a permission"></td>
    <td width="33%"><img src="docs/images/card-finished.png" alt="Hover card of a finished Copilot CLI session"></td>
    <td width="33%"><img src="docs/images/card-working.png" alt="Hover card of a working Codex session"></td>
  </tr>
  <tr>
    <td align="center"><sub>🔴 <b>Needs you</b>: waiting on a permission or a question.</sub></td>
    <td align="center"><sub>🟢 <b>Finished</b>: the last turn is done.</sub></td>
    <td align="center"><sub>🟡 <b>Working</b>: mid-turn.</sub></td>
  </tr>
</table>

## Table of contents

- [Features](#features)
- [Requirements](#requirements)
- [Install](#install)
- [Usage](#usage)
- [SSH monitoring](#ssh-monitoring)
- [Codex approvals](#codex-approvals)
- [Build from source](#build-from-source)
- [Acknowledgments](#acknowledgments)
- [License](#license)

> For how it works, see [GUIDE.md](GUIDE.md) (behaviour and data sources) and [DESIGN.md](DESIGN.md) (visuals and architecture).

## Features

### One glance, every agent

| Icon colour | State | Meaning |
| --- | --- | --- |
| 🟡 Yellow | `working` | Mid-turn: thinking, calling tools, writing |
| 🔴 Red | `needs you` | Waiting on a permission prompt or a question |
| 🟢 Green | `finished` | The last turn is done |
| ⚪ Grey | `ready` | Open, but no turn has run yet |

- Icons appear when a session starts and disappear when it exits. When nothing is running, the strip disappears too.
- Only interactive sessions show up. One-shot prompts, servers, and sub-agents are skipped.

### Details on hover

- Hovering opens a card instantly with the session title, project, model · effort, time in the current state, context-window usage, and tokens written and read.
- The card updates live without flickering or closing.

### Click to jump

- **Ghostty**, **Terminal**, and **iTerm2** select the exact tab or split, **tmux** switches to the pane, and **kitty** and **WezTerm** focus the window.
- Any other terminal is brought to the front.

### Native and light

- Built with Swift and AppKit, with zero dependencies. The download is about 1 MB.
- It polls once a second and reads only the new bytes of each log, with no shell commands per tick.

## Requirements

- macOS 14 Sonoma or later (Apple Silicon or Intel)
- One or more of [Claude Code](https://github.com/anthropics/claude-code), [Codex CLI](https://github.com/openai/codex), or [GitHub Copilot CLI](https://github.com/github/copilot-cli)

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/sjcsoftware/agent-monitor/main/install.sh | bash
```

This installs **AgentMonitor.app** into `/Applications` (or `~/Applications`) and the `agent-monitor` command into `~/.local/bin`.

To update, run `agent-monitor update`. To remove it, run `agent-monitor uninstall`.

## Usage

```bash
agent-monitor set background && agent-monitor set startup   # always on: now and at every login
```

| Command | Does |
| --- | --- |
| `agent-monitor` | Run in this terminal (<kbd>Ctrl C</kbd> quits) |
| `agent-monitor set background` | Run in the background, detached from the terminal |
| `agent-monitor unset background` | Stop the background instance |
| `agent-monitor set startup` | Start automatically at login |
| `agent-monitor unset startup` | Don't start at login |
| `agent-monitor status` | Show what's running and configured |
| `agent-monitor stop` | Quit any running instance |
| `agent-monitor transparent 0`–`100` | Hover card transparency: `0` solid, `100` blur only (default `20`). The backdrop is always blurred |
| `agent-monitor dump` | Print every session as JSON |
| `agent-monitor update` | Update to the latest release |
| `agent-monitor uninstall` | Remove Agent Monitor |

In the menu bar:

| Do this | To |
| --- | --- |
| Hover an icon | See the session's details |
| Click an icon | Bring its terminal window (or tab) to the front |
| Right-click the strip | Toggle Codex approval hooks, or quit |

> The first click on a Ghostty, Terminal, or iTerm2 session asks for permission to control that app, so Agent Monitor can select the exact tab. For other terminals, granting **Accessibility** lets it raise the exact window.

## SSH monitoring

Register each host once using the same destination you use with `ssh`.

```sh
agent-monitor ssh home-workstation
agent-monitor ssh alex@192.0.2.4
agent-monitor ssh list
agent-monitor ssh off --home-workstation
agent-monitor ssh on --home-workstation
agent-monitor ssh off
agent-monitor ssh on
```

The Mac starts the collector when it sees an active OpenSSH connection to a
registered destination. It stops the collector and hides that host's icons
when the last matching connection ends. Global on/off preserves each host's
setting. `ssh list` shows both the saved setting and the live connection state.

The host needs Python 3 on a Linux or macOS account that can read its own agent
files. Agent Monitor sends the read-only collector over SSH and receives
session summaries. There is no remote Agent Monitor installation or running
service to set up. OpenSSH must already trust the host key and have a
noninteractively usable key or SSH agent. Put connection options such as
`Port` in `~/.ssh/config` so the monitor and your terminal use the same settings.

Remote icons have a per-host dashed border. On hover, the host appears in smaller gray text beneath the project folder.
Click to focus the associated local SSH terminal when the connection can be
matched. With shared transports, address translation, and VS Code Remote - SSH,
Agent Monitor also uses window titles and workspace names to choose a window.
Window title matching requires macOS Accessibility access. If several windows
look identical to macOS, Agent Monitor falls back to a matching SSH client.

Remote Claude, Codex, and Copilot sessions are detected from live processes and
their session files. Some state depends on what the agent records. For example,
Codex approvals that are visible only in its terminal UI may show as working.

## Codex approvals

Codex doesn't log its approval prompts, so Agent Monitor uses a tiny Codex lifecycle hook to know when Codex is waiting on you:

```bash
agent-monitor hooks install     # or accept the one-time offer on first launch
```

- This adds one entry per event to `~/.codex/hooks.json` that points at a helper inside the app. Your existing hooks are kept.
- If you move or delete the app, the hook does nothing instead of failing Codex.
- The next time Codex starts, it asks you to trust the new hooks. Choose **Trust**.
- To remove them, run `agent-monitor hooks uninstall`.

Claude Code and Copilot CLI need no setup.

## Build from source

You need the Xcode **Command Line Tools**.

```bash
git clone https://github.com/sjcsoftware/agent-monitor.git
cd agent-monitor
scripts/test.sh         # unit tests
scripts/build.sh        # → dist/AgentMonitor.app and dist/AgentMonitor.zip
dist/AgentMonitor.app/Contents/Resources/agent-monitor
```

## Acknowledgments

- Agent marks: Claude from [simple-icons](https://github.com/simple-icons/simple-icons) (CC0), and Codex and Copilot from [lobe-icons](https://github.com/lobehub/lobe-icons) (MIT). All trademarks belong to their owners.

## License

Copyright © 2026 chaseungjoon.

Agent Monitor is free software: you can redistribute it and/or modify it under the terms of the
[GNU General Public License v3.0](LICENSE) as published by the Free Software Foundation, either
version 3 of the License, or (at your option) any later version. It is distributed in the hope that it
will be useful, but WITHOUT ANY WARRANTY; see the license for details.
