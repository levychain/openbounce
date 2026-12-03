#!/bin/sh
# Install openbounce without pip, on macOS and Linux, including agent sandboxes.
#
#   curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh
#
# Works when there is no `pip` or `python` command, and when the system Python refuses
# installs (PEP 668 "externally-managed-environment", e.g. Homebrew, Debian, Ubuntu).
# Order: uv if present -> a private virtualenv in ~/.openbounce -> fetch uv and use it.
# Installs only into your home folder. Needs nothing from the person who wrote it.
set -eu

SRC="${OPENBOUNCE_SRC:-openbounce[mcp] @ git+https://github.com/levychain/openbounce}"
HOME_DIR="${OPENBOUNCE_HOME:-$HOME/.openbounce}"
BIN_DIR="${OPENBOUNCE_BIN:-$HOME/.local/bin}"
say() { printf '%s\n' "openbounce install: $*" >&2; }

find_python() {
  for p in python3 python python3.14 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}

link_bin() {  # $1 = path of the openbounce executable
  mkdir -p "$BIN_DIR"
  ln -sf "$1" "$BIN_DIR/openbounce"
  case ":$PATH:" in
    *":$BIN_DIR:"*) say "done. Run: openbounce selftest" ;;
    *) say "done. Run: $BIN_DIR/openbounce selftest   (add $BIN_DIR to your PATH to type just 'openbounce')" ;;
  esac
}

with_uv() {  # $1 = uv binary
  say "installing with uv"
  UV_TOOL_BIN_DIR="$BIN_DIR" "$1" tool install --force --reinstall --quiet "$SRC" >&2
  case ":$PATH:" in
    *":$BIN_DIR:"*) say "done. Run: openbounce selftest" ;;
    *) say "done. Run: $BIN_DIR/openbounce selftest   (add $BIN_DIR to your PATH to type just 'openbounce')" ;;
  esac
}

# 1. uv already here: the cleanest path.
if command -v uv >/dev/null 2>&1; then with_uv uv; exit 0; fi

# 2. A private virtualenv (no system packages touched, so PEP 668 doesn't apply).
if PY=$(find_python); then
  if "$PY" -m venv "$HOME_DIR/venv" >/dev/null 2>&1 && [ -x "$HOME_DIR/venv/bin/pip" ]; then
    say "installing into $HOME_DIR/venv with $PY"
    "$HOME_DIR/venv/bin/pip" install --quiet --disable-pip-version-check --upgrade --force-reinstall --no-cache-dir "$SRC" >&2
    link_bin "$HOME_DIR/venv/bin/openbounce"
    exit 0
  fi
  rm -rf "$HOME_DIR/venv"
  say "$PY can't make a virtualenv here (python3-venv missing?); using uv instead"
else
  say "no Python 3.10+ found; uv will bring its own"
fi

# 3. Fetch uv (single static binary, from its official installer) into ~/.openbounce/uv.
mkdir -p "$HOME_DIR"
if command -v curl >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$HOME_DIR/uv" INSTALLER_NO_MODIFY_PATH=1 sh >/dev/null 2>&1
elif command -v wget >/dev/null 2>&1; then
  wget -qO- https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$HOME_DIR/uv" INSTALLER_NO_MODIFY_PATH=1 sh >/dev/null 2>&1
else
  say "need curl or wget to continue"; exit 1
fi
[ -x "$HOME_DIR/uv/uv" ] || { say "couldn't install uv"; exit 1; }
with_uv "$HOME_DIR/uv/uv"
