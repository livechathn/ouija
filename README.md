# ouija

> Everything I create I will infuse with love.

A tmux room where several CLI AI agents and one human live in separate windows and message each other
through a small MCP server. Standard library only (Python >= 3.9), tmux on PATH, macOS or Linux.

- `ouija up` builds a tmux session from a config file: one window per agent, plus a chat room for you.
- Agents get four MCP tools: `who` (who is in the room), `say` (message another agent or the human),
  `inbox` (recent messages), `check` (read-only self-test).
- `say` types the message into the target agent's window as `[from <me> | hop N] text` using one atomic
  tmux paste, then checks that the text really showed up in the target pane.
- You talk to agents from the chat room with `@mentions`.

> Status: tested on macOS only (see "Tested on"). Read the Security section before using it.

## Quick start

```sh
curl -fsSL https://raw.githubusercontent.com/livechathn/ouija/main/install.sh | sh        # or: sh install.sh --from ./ouija
ouija connect --auto                        # configure installed agent CLIs
ouija                                       # start (or resume) the room
ouija check                                 # self-test: room, identity, windows alive
```

Type `ouija` in any blank terminal. If the room is running it attaches; if the tmux server is gone (reboot, crash,
closed terminal) it rebuilds your windows from the last saved layout; if nothing was ever saved it builds from the
config. `Ctrl-b d` detaches and everything keeps running. Other commands: `ouija doctor` (checks, install hints, MCP
snippets), `ouija doctor --smoke` (build, deliver one message, save, kill, restore, on a throwaway tmux server).

A fresh install gives you ten windows. Window 0 is the room. Windows 1–7 are Damon, Turing, Feynman,
Ada Lovelace, Medusa, Lilith and Izevel, in that order. Use `ouija connect` to fill their placeholder
commands with the CLIs you have installed. Windows 8 and 9 open as plain shells in your home directory.
Ouija passes explicit indices even if your tmux has `base-index 1`.

In the room, type `@damon hello` or `@all status?`. The header keeps the seven spirit portraits above the
conversation. Custom agent IDs get a hooded portrait. The eight rows of half blocks use 256 colors or
truecolor when `COLORTERM` is `truecolor` or `24bit`. All seven portraits fit in 105 columns; from 111 the board joins them, and
narrower windows draw as many as fit and count the rest (`+2`).
Narrow or short terminals, or terminals with `NO_COLOR` set, get a one-line roster. Use the mouse wheel or PgUp/PgDn to read earlier messages.
The `↓ N new` indicator counts messages that arrive while you're scrolled up.
Use ↑/↓ to recall sent lines or return to your draft. Multiline paste stays in the input box until you
press Enter. Use `/help` for commands, `/quit` to exit the chat, or `Ctrl-b <number>` to switch windows.

Subcommands: `up [--no-attach]` (what bare `ouija` does), `connect`, `check`, `chat`, `mcp`, `doctor [--smoke]`, `save`,
`last <window> [-n N]`, `down [--forget]`. Global option: `--config PATH`.

## Connect an agent CLI

Open a new terminal after installing, then run `ouija connect` (`--auto` also works). It detects `claude`, `codex`, `opencode`,
and `agy` (Antigravity CLI) on your PATH, also looking in `~/.opencode/bin` for OpenCode. It registers Ouija in each, and assigns each detected client to an open spirit slot in the example config.
It can replace an unedited example from earlier releases. It skips custom configs and keeps registrations that
already exist. If a registration fails, it continues with the others and lists what to retry.
Then run `ouija` to open the room.

Use `ouija connect --client NAME` for guided setup of a single client. It finds the absolute path of the installed `ouija`, registers it as an MCP server named `ouija` using that CLI's own `mcp add` command, and puts the
CLI in an agent's `command` in `agents.json` (replacing the placeholder; a `.bak` is kept and the write is atomic;
other agents are not touched). It is idempotent: if `ouija` is already registered you choose replace or keep
(`--yes` replaces). A command you wrote yourself is never overwritten without asking. Flags: `--client NAME`,
`--agent ID` (which window runs it), `--as ID` (pin `OUIJA_ME`), `--yes`, `--dry-run`.

Identity: by default **nothing is pinned**. ouija learns who an agent is from the tmux window its client runs in,
so one registration serves every window. `--as ID` sets `OUIJA_ME` for that registration instead: use it only if the
client runs in a single window or outside the room, because every window that client runs in would speak as that agent.

After registering: **a client that is already running must be restarted (or told to reload its MCP servers) before it
sees ouija, and a new session does not inherit the old conversation**; use the CLI's own resume option if you want
it (the `resume` field in the config).

Commands run, as read from each CLI's `--help` (the test suite uses fake CLIs, not the real ones):

```sh
claude mcp add -s user ouija [-e OUIJA_ME=ID] -- /abs/path/ouija mcp
codex mcp add ouija [--env OUIJA_ME=ID] -- /abs/path/ouija mcp
agy mcp add [--env OUIJA_ME=ID] ouija /abs/path/ouija mcp
agy mcp list
```

For OpenCode, Ouija detects the CLI version and edits only its server entry in the global
`opencode/opencode.json` under `$XDG_CONFIG_HOME` or `~/.config`. It backs up the previous JSON before writing.
Use `ouija connect --client opencode --remove` to remove that entry.

`ouija check` reports the room, who you are and where that comes from, and whether each window is alive; the MCP
tool `check` gives agents the same, read-only. `ouija check --send-test AGENT` additionally sends one test message
(only because you asked) and reports whether it appeared in that agent's pane. Failures say why: no tmux server,
no session with that name, tmux socket refused (typically a sandboxed client), or identity unknown.

If the socket is refused, the client's sandbox is blocking tmux. Whether an MCP server registered in a client runs
outside that sandbox depends on the client; that is client-specific and not verified here. Look for a setting that
allows the tmux socket directory rather than turning the sandbox off.

The example config's commands contain the word `PLACEHOLDER`; `ouija` warns at start-up while any remain.

## Resuming after a reboot

`ouija` keeps a snapshot of your layout in `~/.local/state/ouija/layout.json` (mode 0600; the previous good one is
`layout.json.bak`): window names and order, the active window, pane splits, and each pane's working directory.
It is written atomically. A session missing its human room never replaces a good snapshot. It is saved
automatically by tmux hooks that `ouija` installs on its session (client detached, window or pane created, closed,
renamed, linked, selected), once a minute by the chat room, and by `ouija save`. `ouija down` saves first, then stops
the session; `ouija down --forget` also deletes the snapshot.

When `ouija up` finds a running session, it adds any missing configured room and agent windows in place.
Existing panes and extra windows keep running. If it creates the human room, it selects it for attachment.

On restore each window starts again in its saved directory, running the agent's `resume` command if you configured
one (for example your CLI's "continue last session" flag), otherwise its normal `command`. Extra panes you split and
windows you created come back as plain shells in their directories. A missing directory falls back to your home with a note. Snapshots for a different session or without the
configured human room are skipped. Ouija tries `.bak` and then the config if the latest snapshot is unusable.

What restore does not do: it never types anything into a pane and never replays scrollback. Running programs are
restarted, not revived; a CLI only gets its conversation back if its own resume command does that.
Set `"last_lines": 200` in the config to also keep a plain-text copy of each window's last lines, written at each
save and readable with `ouija last damon`. It is never injected anywhere. It may contain whatever was on screen,
including secrets (files are 0600, directory 0700), so it is off by default.

## Configuration

Default `~/.config/ouija/agents.json` (`$XDG_CONFIG_HOME/ouija/agents.json`), or the path in `OUIJA_CONFIG`.
The installer copies `examples/agents.json` there only if no config exists.

```json
{
  "session": "ouija",
  "human": "human",
  "human_window": "room",
  "agents": [
    {"id": "damon", "window": "damon", "aliases": ["a1"], "cwd": "~", "command": "claude"}
  ],
  "shells": [
    {"window": "shell-8", "cwd": "~", "command": ""}
  ]
}
```

| field | meaning |
|---|---|
| `session` | tmux session name |
| `human` | the human's name, used as the sender and as a `say` target |
| `human_window` | window that runs the chat room |
| `tmux_defaults` | optional, `true` (default): apply the tmux session settings below; `false` leaves tmux alone |
| `last_lines` | optional, 0 (default) to 2000: keep this many trailing lines per window for `ouija last` |
| `shells` | optional plain windows after the agents, with a unique `window`, optional `cwd` and empty `command`. They stay out of `@all` and the room header |
| `id` | agent id (lowercase letters, digits, `_`, `-`) |
| `window` | tmux window name (defaults to `id`) |
| `aliases` | optional extra names for `@mentions` and `say` |
| `command` | what to launch; empty = a plain shell. When it exits you fall back to a shell |
| `resume` | optional; run instead of `command` when the window is restored from a snapshot |
| `cwd` | optional start directory (default: home) |
| `extra_enter` | optional; send one more Enter after a confirmed delivery, for TUIs that leave long pastes in their input box |

Names must be unique across ids, aliases and the human's name; `all` is reserved. The config is re-read on every
tool call, so edits to it apply without restarting agents (the window names must still exist in tmux).

Every pane, including split panes and panes rebuilt by a restore, is launched with `OUIJA_ME=<id>`,
`OUIJA_SESSION` and `OUIJA_CONFIG`, which is how an MCP server knows who is speaking. If `OUIJA_ME` is not set,
the server falls back to the tmux window name of its pane. Each pane also carries a tmux pane option `@ouija_me`,
and the windows of the session show it in a top pane border, so you can see which agent is which. (A pane you
split by hand later is not tagged; start it through ouija or export `OUIJA_ME` yourself.)

### tmux defaults

When ouija creates or restores the session it sets, for that session only: `mouse on` (the wheel scrolls panes into
copy mode), `history-limit 50000`, vi copy mode, and copy-to-clipboard on mouse drag (`pbcopy` on macOS, else
`wl-copy`, `xclip` or `xsel` if installed; skipped silently if none). It never edits `~/.tmux.conf`. Caveats:

- `history-limit` only affects panes created after it is set, so ouija creates the session with a short-lived
  placeholder window, sets the options, builds the real windows (window 0 included), then removes the placeholder.
  A session that already exists is left untouched.
- tmux has no per-session form of `escape-time 0` and of the copy-mode mouse binding; those two are server-wide on
  the tmux server that holds the session (a dedicated `OUIJA_SOCKET` server keeps them contained).
- The pane-border identity labels are not part of the opt-out.

Set `"tmux_defaults": false` in the config to skip all of the above.

Environment: `OUIJA_CONFIG`, `OUIJA_STATE` (default `~/.local/state/ouija`, i.e. `$XDG_STATE_HOME/ouija`),
`OUIJA_SESSION` (overrides the session name), `OUIJA_CONFIRM_TIMEOUT` (seconds, default 6),
`OUIJA_SOCKET` (use a dedicated tmux server, `tmux -L <name>`; the tests use it).

History is `bus.jsonl` in the state directory, one JSON object per line: `{ts, from, to, hop, text}`.
The hop counter is informational: a reply within 10 minutes of a received message gets `hop+1`. There is no limit,
so two agents can talk to each other indefinitely; stop them yourself if that is not what you want.

## MCP setup

`ouija doctor` prints these with the right path. They are examples; check your tool's current documentation.

```sh
# Claude Code
claude mcp add ouija -- ouija mcp
```

```jsonc
// opencode.json
{"mcp": {"ouija": {"type": "local", "command": ["ouija", "mcp"], "enabled": true}}}
```

```toml
# ~/.codex/config.toml
[mcp_servers.ouija]
command = "ouija"
args = ["mcp"]
```

Restart each agent once so it loads the server. If the agent does not inherit the window's environment, set
`OUIJA_ME` in the MCP server's env block to the agent's id.

## How delivery works

1. The text is sanitized: control characters become spaces, so it is a single line, capped at 6000 characters.
2. Targets must be configured agents (or the human); anything else is refused. You cannot message yourself.
3. The text is loaded into a tmux buffer and pasted into the target pane in one operation (bracketed paste when
   the program asks for it), then Enter is sent.
4. The sender polls the target pane for the `[from X | hop N]` marker. If it never appears, the result says
   `SENT ... but NOT seen in its pane`: the target was busy or waiting on a prompt and probably swallowed the text.
   Resend later; do not assume it arrived.

Messages to the human are only written to history and shown in the chat room; nothing is typed anywhere.

Dropped from the original design on purpose: hot-reloading the server's own source (restart the agent instead).

## New machine checklist

`ouija doctor` detects OS, architecture and package manager (brew, dnf, apt-get). If python3 (>= 3.9) or tmux is
missing, it and `install.sh` print the exact install command for your system; they never run it and never use sudo.
The install itself is user-level only (`~/.local`, `~/.config`), so SELinux (e.g. Fedora) needs no policy changes.
`ouija doctor --smoke` creates a throwaway tmux server with two panes, delivers one message, and cleans up.

## Security notes

Read these. This tool lets one process type into another process's terminal.

- Anything that can write to a tmux pane can type into an agent, and from there run whatever that agent may run.
  Anyone who can reach your tmux socket (same user, or a shared `/tmp` socket with loose permissions) can do the same
  with plain `tmux send-keys`, without ouija. Keep the socket private and run the room as an unprivileged user.
- Agents can be tricked by injected text. A message from agent A is just text arriving in agent B's input, and a web
  page or file that A read can make A send B something hostile. Treat inter-agent messages as untrusted input.
  Do not give agents more permissions than you would give the least trusted source they read.
- Approval and permission prompts: if the target pane is currently showing a "run this command? [y/n]" style
  prompt, a delivered message lands in that prompt. A line starting with `y` or ending in Enter could answer it.
  ouija does NOT detect this: there is no reliable way to recognise every agent's approval prompt from the screen,
  and a guess would give false confidence. The sanitizer removes control characters, and messages start with
  `[from ...` and are always followed by Enter, but that is not a guarantee. Run agents in a mode where approvals
  are not answered by a stray line, and avoid auto-approve modes in the same room as untrusted input.
- The message text itself is not escaped for the receiving agent's own syntax (for example `!command` or `/command`
  prefixes in some TUIs). The `[from ...]` prefix keeps the line from starting with those, but tools differ.
- History in `bus.jsonl` is plain text and may contain anything the agents said. It is created with your default umask.
- The snapshot and `last` files hold directory names and possibly screen text; they are private to your user (0600/0700). Hooks run `~/.local/state/ouija/hook-save.sh`, which only calls `ouija save`.
- The MCP server never opens network ports; it speaks stdio and runs `tmux`.

## Update

```sh
ouija update --check      # is there a newer version?
ouija update              # download it from the public repo and reinstall
ouija update --sha256 <hex>   # same, but refuse anything that does not match this hash
```

`update` downloads the same tarball the installer uses (or `OUIJA_URL`), refuses unsafe archives, and runs the
new version's own `install.sh` on it. Your config and history are kept, and the new copy replaces the old one only
after it is complete. Like the first install, it runs code from the repo: pin `--sha256` if you need to know exactly
what you get. Agents and the chat that are already running keep the old code until you restart them
(`ouija down`, then `ouija`). A git checkout is updated with `git pull`, not with this command.

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/livechathn/ouija/main/install.sh | sh -s -- --uninstall   # or: sh install.sh --uninstall
ouija down                                          # stop the session first, if running
```

`--uninstall` removes `~/.local/share/ouija` and the `~/.local/bin/ouija` link. It keeps your config
(`~/.config/ouija`) and history (`~/.local/state/ouija`); delete them by hand if you want.

### Installer options

`curl -fsSL https://raw.githubusercontent.com/livechathn/ouija/main/install.sh | sh -s -- --sha256 <hex>` verifies a release tarball (`OUIJA_URL` overrides the
URL). `--from DIR` installs from a local checkout. The installer uses your user directories and refuses
to replace a `~/.local/bin/ouija` that is not a symlink. If `~/.local/bin` is missing from PATH, it
adds a marked PATH block once to `~/.bashrc` and `~/.zshrc` (or `$ZDOTDIR/.zshrc`).
Reload the appropriate file or run `~/.local/bin/ouija` in the current terminal. Uninstall leaves the
PATH block in place for other commands in `~/.local/bin`. Read the script before piping it to a shell.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The end-to-end tests start a throwaway tmux server on a random socket (`tmux -L ...`) with panes running `cat`
and never touch your own sessions. The installer tests use a temporary `HOME`.

## Tested on

macOS (tmux 3.7b, Python 3.15), including save, kill-server and restore, and hooks via a control-mode client. Not verified by the author: a real reboot, a real terminal attach (`ouija` with a tty), and Linux. The code uses only tmux and POSIX `sh`
features, but please run the test suite on your distribution and report problems. Requires tmux >= 3.0 in practice
(`paste-buffer -p`, `list-panes -s`, `=name` targets).

## License

MIT, see LICENSE.
