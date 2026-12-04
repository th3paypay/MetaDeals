#!/usr/bin/env bash
# Render the sample glasses cards on the phone (debug intent) and pull them into one contact sheet.
# Usage: glance_preview.sh OUT.png   (phone over adb at $ADB_TARGET, default 192.168.1.60:5555)
set -euo pipefail
OUT=${1:?out.png}
A="$HOME/.local/bin/adb -s ${ADB_TARGET:-192.168.1.60:5555}"
TMP=$(mktemp -d)
$A shell rm -f '/sdcard/Android/data/com.cardscout.glasses/files/glance_*.png'
$A shell am start -n com.cardscout.glasses/com.cardscout.glasses.MainActivity >/dev/null
sleep 2
$A shell am start -n com.cardscout.glasses/com.cardscout.glasses.MainActivity --ez glance_preview true >/dev/null 2>&1
sleep 3
$A pull /sdcard/Android/data/com.cardscout.glasses/files/ "$TMP" >/dev/null
python3 - "$TMP" "$OUT" <<'PY'
import glob, sys
from PIL import Image
files = sorted(glob.glob(sys.argv[1] + "/**/glance_*.png", recursive=True), key=lambda f: int(f.rsplit("_", 1)[1][:-4]))
ims = [Image.open(f) for f in files]
W, H, cols = 600, 420, 3
rows = (len(ims) + cols - 1) // cols
g = Image.new("RGB", (cols * W + (cols - 1) * 16, rows * H + (rows - 1) * 16), (38, 38, 42))
for i, im in enumerate(ims):
    g.paste(im, ((i % cols) * (W + 16), (i // cols) * (H + 16)))
g.save(sys.argv[2])
print(len(ims), "cards")
PY
