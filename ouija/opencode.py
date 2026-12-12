"""Edit only Ouija's server entry in the OpenCode global JSON config."""

import json
import os
import re
import stat
import tempfile
from pathlib import Path

from .config import ConfigError


def config_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "opencode" / "opencode.json"


def _replace(path: Path, content: bytes, mode: int) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), mode)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def set_server(version: str, launcher: str = "", identity: str = "", *, remove: bool = False, keep_existing: bool = False) -> bool:
    major = re.fullmatch(r"(\d+)\.\d+\.\d+(?:[-+].+)?", version.strip())
    if major is None:
        raise ConfigError("could not identify the OpenCode version")
    path = config_file().resolve()
    exists = path.exists()
    original = path.read_bytes() if exists else b""
    try:
        data = json.loads(original) if exists else {}
    except (UnicodeError, ValueError) as exc:
        raise ConfigError(f"OpenCode config is not valid JSON: {path} ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"expected a JSON object in {path}")
    mcp = data.get("mcp", {})
    if not isinstance(mcp, dict):
        raise ConfigError(f"expected an MCP object in {path}")
    v2 = int(major[1]) >= 2
    servers = mcp.get("servers", {}) if v2 else mcp
    if not isinstance(servers, dict):
        raise ConfigError(f"expected an MCP servers object in {path}")
    if remove:
        if "ouija" not in servers:
            return False
        del servers["ouija"]
    else:
        entry = {"type": "local", "command": [launcher, "mcp"]}
        if not v2:
            entry["enabled"] = True
        if identity:
            entry["environment"] = {"OUIJA_ME": identity}
        if (keep_existing and "ouija" in servers) or servers.get("ouija") == entry:
            return False
        servers["ouija"] = entry
    if v2:
        mcp["servers"] = servers
    data["mcp"] = mcp
    path.parent.mkdir(parents=True, exist_ok=True)
    if exists:
        if path.read_bytes() != original:
            raise ConfigError(f"OpenCode config changed during registration: {path}")
        _replace(path.with_name(path.name + ".ouija.bak"), original, 0o600)
    elif path.exists():
        raise ConfigError(f"OpenCode config appeared during registration: {path}")
    mode = stat.S_IMODE(path.stat().st_mode) if exists else 0o600
    _replace(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), mode)
    return True
