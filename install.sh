#!/data/data/com.termux/files/usr/bin/env bash
# Holy Arm one-shot installer for Termux (Android / ARM).
set -e

echo "[*] installing base packages..."
pkg update -y && pkg install -y python git clang

echo "[*] cloning Holy Arm..."
rm -rf Holy-Arm
git clone https://github.com/Genom-C/Holy-Arm.git
cd Holy-Arm

echo "[*] installing the toolchain (pip)..."
pip install .

echo
echo "[*] smoke test..."
ha run examples/hello.ha

cat <<'EOS'

  Holy Arm installed.

  Quick start:
    ha run  examples/fib.ha        # simulate on the HA-VM
    ha prove examples/fib.ha       # ask the Witness for a proof report
    ha isa                         # list the instruction set
    ha build examples/fib.ha --emit arm64 -o fib.s
    cc runtime/ha_rt.c fib.s -o fib && ./fib   # run on THIS arm device

EOS
