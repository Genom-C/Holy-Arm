#!/usr/bin/env bash
# ========================================================================
# Holy Arm installer -- Termux / Debian+Ubuntu / Arch / Fedora / macOS.
# Zero dependencies beyond python3 and git: no compiler, no pip packages.
#   curl -sSL https://raw.githubusercontent.com/Genom-C/Holy-Arm/main/install.sh | bash
#   install.sh --uninstall   (from the repo, removes everything)
# ========================================================================
set -e

REPO="https://github.com/Genom-C/Holy-Arm.git"
PREFIX=""
UNINSTALL=0
[ "$1" = "--uninstall" ] && UNINSTALL=1

detect_prefix() {
    if command -v termux-info >/dev/null 2>&1 || [ -n "$TERMUX_VERSION" ]; then
        PREFIX="/data/data/com.termux/files/usr"
    elif [ "$(uname)" = "Darwin" ]; then
        PREFIX="/usr/local"
    elif command -v pacman >/dev/null 2>&1; then
        PREFIX="/usr/local"
    else
        PREFIX="$HOME/.local"
    fi
}

install_deps() {
    echo "[*] checking python3 + git..."
    if command -v python3 >/dev/null 2>&1 && command -v git >/dev/null 2>&1; then
        echo "    ok"; return
    fi
    if command -v pkg >/dev/null 2>&1; then            # Termux
        pkg update -y && pkg install -y python git
    elif command -v apt-get >/dev/null 2>&1; then      # Debian / Ubuntu / Kali
        sudo apt-get update -y && sudo apt-get install -y python3 python3-pip git
    elif command -v pacman >/dev/null 2>&1; then       # Arch / Manjaro
        sudo pacman -Sy --noconfirm python git
    elif command -v dnf >/dev/null 2>&1; then          # Fedora / RHEL
        sudo dnf install -y python3 git
    elif command -v apk >/dev/null 2>&1; then          # Alpine
        sudo apk add python3 git
    elif command -v brew >/dev/null 2>&1; then         # macOS
        brew install python git
    else
        echo "!! no known package manager found; install python3 + git manually" >&2
        exit 1
    fi
}

uninstall() {
    detect_prefix
    echo "[*] removing Holy Arm..."
    rm -rf "$PREFIX/share/holyarm"
    rm -f  "$PREFIX/bin/ha"
    echo "removed."
    exit 0
}

[ "$UNINSTALL" = "1" ] && uninstall
install_deps
detect_prefix

echo "[*] fetching Holy Arm..."
rm -rf /tmp/holyarm-install
git clone --depth 1 "$REPO" /tmp/holyarm-install

echo "[*] installing to $PREFIX/share/holyarm ..."
mkdir -p "$PREFIX/share/holyarm" "$PREFIX/bin"
cp -r /tmp/holyarm-install/holyarm /tmp/holyarm-install/examples \
      /tmp/holyarm-install/tests /tmp/holyarm-install/docs \
      /tmp/holyarm-install/ha /tmp/holyarm-install/install.sh \
      /tmp/holyarm-install/pyproject.toml /tmp/holyarm-install/README.md \
      /tmp/holyarm-install/LICENSE \
      "$PREFIX/share/holyarm/" 2>/dev/null || true
HA="$PREFIX/share/holyarm/ha"
chmod +x "$HA"
ln -sf "$HA" "$PREFIX/bin/ha"

echo "[*] smoke test..."
cd "$PREFIX/share/holyarm"
"$PREFIX/bin/ha" run examples/hello.ha

cat <<EOS

  Holy Arm v0.3 installed.

  Quick start:
    ha run  examples/fib.ha            # simulate (Witness on)
    ha run  examples/fib.ha --no-guard # simulate on the raw machine
    ha bench                           # guard vs raw speed
    ha build examples/hello.ha --elf -o hello   # standalone ARM64 binary!
    ha elfrun hello                    # run it on the subset simulator
    ha isa                             # the instruction set
    ha new myproj                      # scaffold a project

  On ARM silicon the built ELF runs directly: chmod +x hello && ./hello

EOS
rm -rf /tmp/holyarm-install
