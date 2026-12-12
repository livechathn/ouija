#!/bin/sh
# ouija installer. No sudo. Installs to ~/.local/share/ouija and links ~/.local/bin/ouija.
#
#   curl -fsSL https://raw.githubusercontent.com/livechathn/ouija/main/install.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/livechathn/ouija/main/install.sh | sh -s -- --sha256 <hex>   # verify the release tarball
#   sh install.sh --from ./ouija-open                           # install from a local checkout
#   sh install.sh --uninstall                                   # remove (config and history are kept)
#   ouija update                                                # later: update from the public repo
#
# OUIJA_URL overrides the tarball URL. Your existing config is never overwritten.
set -eu

URL="${OUIJA_URL:-https://github.com/livechathn/ouija/archive/refs/heads/main.tar.gz}"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/ouija"
LINK="$HOME/.local/bin/ouija"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/ouija/agents.json"
SHA="" FROM="" UNINSTALL=0

while [ $# -gt 0 ]; do
  case "$1" in
    --sha256) SHA="${2:?--sha256 needs a value}"; shift 2 ;;
    --from) FROM="${2:?--from needs a directory}"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

if [ "$UNINSTALL" = 1 ]; then
  [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$DEST/bin/ouija" ] && rm "$LINK" && echo "removed $LINK"
  [ -d "$DEST" ] && rm -rf "$DEST" && echo "removed $DEST"
  echo "kept: your config ($CONF) and history (~/.local/state/ouija); delete them by hand if you want."
  exit 0
fi

missing=""
command -v python3 >/dev/null 2>&1 || missing="$missing python3"
command -v tmux >/dev/null 2>&1 || missing="$missing tmux"
if command -v python3 >/dev/null 2>&1 && ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  missing="$missing python3(>=3.9)"
fi
if [ -n "$missing" ]; then
  echo "WARNING: missing:$missing (ouija will not run without them)" >&2
  os="$(uname -s)"; arch="$(uname -m)"; pkgs=""
  case "$missing" in *python3*) pkgs="python3" ;; esac
  case "$missing" in *tmux*) pkgs="$pkgs tmux" ;; esac
  if command -v brew >/dev/null 2>&1; then echo "detected $os/$arch with Homebrew. Run yourself: brew install ${pkgs# }" >&2
  elif command -v dnf >/dev/null 2>&1; then echo "detected $os/$arch with dnf. Run yourself: sudo dnf install -y ${pkgs# }" >&2
  elif command -v apt-get >/dev/null 2>&1; then echo "detected $os/$arch with apt. Run yourself: sudo apt-get install -y ${pkgs# }" >&2
  elif [ "$os" = Darwin ]; then echo "detected $os/$arch without Homebrew. Install it from https://brew.sh, then: brew install ${pkgs# }" >&2
  else echo "detected $os/$arch, no known package manager (brew, dnf, apt): install${pkgs} with your system's tools" >&2; fi
fi

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' 0
if [ -n "$FROM" ]; then
  src="$FROM"
else
  command -v curl >/dev/null 2>&1 || { echo "curl is required" >&2; exit 1; }
  curl -fsSL "$URL" -o "$tmp/ouija.tar.gz"
  if command -v sha256sum >/dev/null 2>&1; then got="$(sha256sum "$tmp/ouija.tar.gz" | cut -d' ' -f1)"
  else got="$(shasum -a 256 "$tmp/ouija.tar.gz" | cut -d' ' -f1)"; fi
  if [ -n "$SHA" ]; then
    [ "$got" = "$SHA" ] || { echo "SHA-256 mismatch: expected $SHA, got $got. Nothing installed." >&2; exit 1; }
    echo "SHA-256 verified"
  else
    echo "note: no --sha256 given, tarball not verified" >&2
  fi
  mkdir "$tmp/src"; tar -xzf "$tmp/ouija.tar.gz" -C "$tmp/src" --strip-components=1
  src="$tmp/src"
fi
[ -f "$src/bin/ouija" ] && [ -d "$src/ouija" ] || { echo "not an ouija source tree: $src" >&2; exit 1; }

if [ -e "$LINK" ] && [ ! -L "$LINK" ]; then echo "$LINK exists and is not a symlink; not touching it" >&2; exit 1; fi
# Build the new copy next to the old one, then swap, so a failed copy never leaves a broken install.
mkdir -p "$(dirname "$DEST")" "$(dirname "$LINK")"
rm -rf "$DEST.new" "$DEST.old"; mkdir "$DEST.new"
cp -R "$src/bin" "$src/ouija" "$src/examples" "$DEST.new/"
[ -f "$src/install.sh" ] && cp "$src/install.sh" "$DEST.new/install.sh"
chmod +x "$DEST.new/bin/ouija"
if [ -n "$FROM" ]; then printf 'source=local\n' > "$DEST.new/.source"
else printf 'source=%s\nsha256=%s\n' "$URL" "$got" > "$DEST.new/.source"; fi
[ -e "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$DEST.new" "$DEST"; rm -rf "$DEST.old"
ln -sf "$DEST/bin/ouija" "$LINK"
echo "installed to $DEST, linked $LINK"

if [ -e "$CONF" ]; then echo "config kept: $CONF"
else mkdir -p "$(dirname "$CONF")"; cp "$DEST/examples/agents.json" "$CONF"; echo "example config written: $CONF"; fi

add_path() {
  rc="$1"
  if [ -f "$rc" ] && grep -Fxq '# ouija: local bin on PATH' "$rc"; then
    return
  fi
  mkdir -p "$(dirname "$rc")"
  cat >> "$rc" <<'EOF'

# ouija: local bin on PATH
case ":$PATH:" in
  *":$HOME/.local/bin:"*|*":$HOME/.local/bin/:"*) ;;
  *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
EOF
  echo "added ~/.local/bin to PATH in $rc"
}

case ":$PATH:" in
  *":$HOME/.local/bin:"*|*":$HOME/.local/bin/:"*) ;;
  *)
    add_path "${ZDOTDIR:-$HOME}/.zshrc"
    add_path "$HOME/.bashrc"
    echo "Reload your shell startup file, or use $LINK in this terminal."
    ;;
esac
cat <<EOF

Next steps:
  1. ouija connect --auto  # registers installed agent CLIs and sets up the example config
  2. ouija                 # start or rejoin the room (Ctrl-b d detaches)
  optional: ouija doctor   # check the setup
  later: ouija update # get the latest version from the public repo
EOF
