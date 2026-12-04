#!/usr/bin/env bash
# Build the Android companion app ON THE DGX SPARK (aarch64). Google's aapt2 only ships for x86-64, so it runs under
# QEMU user-mode emulation with an x86 glibc sysroot, all unpacked from Ubuntu's own packages into ~/.local/opt (no sudo).
# One-time setup (signature-verified against Ubuntu's archive index; see HARDWARE_SETUP.md section 3, option D):
#   ~/.local/opt/qemu/usr/bin/qemu-x86_64-static      (qemu-user-static, arm64)
#   ~/.local/opt/x86-sysroot/{lib64,usr/lib/x86_64-linux-gnu}  (libc6 + libgcc-s1, amd64)
#   ~/.local/opt/aapt2-qemu/aapt2 (wrapper) + aapt2-x86.bin (AGP's aapt2)
# Usage: scripts/build_android.sh [meta|mock]   -> android/app/build/outputs/apk/<flavor>/debug/*.apk
set -euo pipefail
FLAVOR="${1:-meta}"
cd "$(dirname "$0")/../android"
export JAVA_HOME="${JAVA_HOME:-$HOME/.local/opt/jdk17}"
AAPT2="$HOME/.local/opt/aapt2-qemu/aapt2"
"$AAPT2" version >/dev/null || { echo "aapt2 under QEMU not set up (see header)"; exit 1; }
./gradlew -q -Pandroid.aapt2FromMavenOverride="$AAPT2" ":app:assemble${FLAVOR^}Debug"
ls -la "app/build/outputs/apk/$FLAVOR/debug/"
