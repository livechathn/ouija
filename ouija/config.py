"""Configuration: paths, loading and validation of agents.json."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
WINDOW_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
RESERVED = {"all"}


class ConfigError(Exception):
    pass


def config_path() -> Path:
    env = os.environ.get("OUIJA_CONFIG", "").strip()
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return Path(base).expanduser() / "ouija" / "agents.json"


def state_dir() -> Path:
    env = os.environ.get("OUIJA_STATE", "").strip()
    if env:
        p = Path(env).expanduser()
    else:
        base = os.environ.get("XDG_STATE_HOME", "").strip() or "~/.local/state"
        p = Path(base).expanduser() / "ouija"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class Agent:
    id: str
    window: str
    aliases: List[str] = field(default_factory=list)
    command: str = ""
    resume: str = ""
    cwd: str = ""
    extra_enter: bool = False


@dataclass(frozen=True)
class Shell:
    window: str
    cwd: str = ""


@dataclass
class Config:
    session: str
    human: str
    human_window: str
    agents: List[Agent]
    last_lines: int = 0
    tmux_defaults: bool = True
    path: Optional[Path] = None
    shells: List[Shell] = field(default_factory=list)
    _names: Dict[str, Tuple[str, Optional[Agent]]] = field(default_factory=dict, repr=False)

    def resolve(self, name: str) -> Optional[Tuple[str, Optional[Agent]]]:
        """('agent', Agent) | ('human', None) | None for an id, alias or window name."""
        return self._names.get(str(name).strip().lower())

    def agent_by_window(self, window: str) -> Optional[Agent]:
        for a in self.agents:
            if a.window == window:
                return a
        return None


def _str(d: dict, key: str, where: str, default: Optional[str] = None) -> str:
    v = d.get(key, default)
    if not isinstance(v, str):
        raise ConfigError(f"{where}: '{key}' must be a string")
    return v


def validate(data: object, path: Optional[Path] = None) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config must be a JSON object")
    session = _str(data, "session", "config", "ouija")
    if not WINDOW_RE.match(session):
        raise ConfigError(f"config: invalid session name {session!r} (letters, digits, _ and - only)")
    human = _str(data, "human", "config", "human").lower()
    if not ID_RE.match(human):
        raise ConfigError(f"config: invalid human name {human!r} (lowercase letters, digits, _ and -)")
    hwin = _str(data, "human_window", "config", "room")
    if not WINDOW_RE.match(hwin):
        raise ConfigError(f"config: invalid human_window {hwin!r}")
    last = data.get("last_lines", 0)
    if isinstance(last, bool) or not isinstance(last, int) or not 0 <= last <= 2000:
        raise ConfigError("config: 'last_lines' must be an integer from 0 to 2000")
    tdef = data.get("tmux_defaults", True)
    if not isinstance(tdef, bool):
        raise ConfigError("config: 'tmux_defaults' must be true or false")
    raw = data.get("agents")
    if not isinstance(raw, list) or not raw:
        raise ConfigError("config: 'agents' must be a non-empty list")

    names: Dict[str, Tuple[str, Optional[Agent]]] = {human: ("human", None)}
    windows = {hwin}
    agents: List[Agent] = []
    for i, item in enumerate(raw):
        where = f"agents[{i}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{where}: must be an object")
        aid = _str(item, "id", where, "").lower()
        if not ID_RE.match(aid):
            raise ConfigError(f"{where}: invalid id {aid!r} (lowercase letters, digits, _ and -)")
        win = _str(item, "window", where, aid)
        if not WINDOW_RE.match(win):
            raise ConfigError(f"{where}: invalid window name {win!r}")
        if win in windows:
            raise ConfigError(f"{where}: duplicate window name {win!r}")
        windows.add(win)
        aliases = item.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(x, str) for x in aliases):
            raise ConfigError(f"{where}: 'aliases' must be a list of strings")
        agent = Agent(id=aid, window=win, aliases=[x.lower() for x in aliases],
                      command=_str(item, "command", where, ""), resume=_str(item, "resume", where, ""), cwd=_str(item, "cwd", where, ""),
                      extra_enter=bool(item.get("extra_enter", False)))
        for n in [aid] + agent.aliases:
            if not ID_RE.match(n):
                raise ConfigError(f"{where}: invalid name {n!r}")
            if n in RESERVED:
                raise ConfigError(f"{where}: {n!r} is reserved")
            if n in names:
                raise ConfigError(f"{where}: name {n!r} is already used")
            names[n] = ("agent", agent)
        agents.append(agent)
    raw_shells = data.get("shells", [])
    if not isinstance(raw_shells, list):
        raise ConfigError("config: 'shells' must be a list")
    shells = []
    for i, item in enumerate(raw_shells):
        where = f"shells[{i}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{where}: must be an object")
        win = _str(item, "window", where, "")
        if not WINDOW_RE.match(win):
            raise ConfigError(f"{where}: invalid window name {win!r}")
        if win in windows:
            raise ConfigError(f"{where}: duplicate window name {win!r}")
        if _str(item, "command", where, ""):
            raise ConfigError(f"{where}: plain shell command must be empty")
        windows.add(win)
        shells.append(Shell(window=win, cwd=_str(item, "cwd", where, "")))

    for a in agents:                      # window names also resolve, if they don't clash
        names.setdefault(a.window.lower(), ("agent", a))
    return Config(session=session, human=human, human_window=hwin, agents=agents, last_lines=last, tmux_defaults=tdef, path=path, shells=shells, _names=names)


def load(path: Optional[Path] = None) -> Config:
    p = Path(path) if path else config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config not found: {p} (copy examples/agents.json there, or set OUIJA_CONFIG)")
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read {p}: {e}")
    cfg = validate(data, p)
    if os.environ.get("OUIJA_SESSION", "").strip():
        cfg.session = os.environ["OUIJA_SESSION"].strip()
    return cfg


PLACEHOLDER = "PLACEHOLDER"


def is_placeholder(command: str) -> bool:
    return PLACEHOLDER in command


def placeholder_agents(cfg: Config) -> List[Agent]:
    return [a for a in cfg.agents if is_placeholder(a.command)]
