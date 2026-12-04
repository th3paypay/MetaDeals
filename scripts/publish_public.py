#!/usr/bin/env python3
"""Export a sanitized copy of the committed tree for the public repo, and refuse if any secret survives.

  python3 scripts/publish_public.py OUT_DIR [--ref HEAD]

What it does:
  1. `git archive REF` into OUT_DIR (tracked files only: .env, local.properties, research notes, datasets and
     anything else git-ignored never leave this machine). OUT_DIR's own .git is kept, so the public repo just gets
     a new commit on top; the private history is never pushed.
  2. Drops the paths listed as `exclude <glob>` in .public-redact (git-ignored), e.g. other sellers' listing photos.
  3. Applies the `replace <regex><TAB><replacement>` lines in .public-redact to every text file (names, home city,
     store name, home IPs).
  4. Scans the result and exits non-zero, naming only the file, if it still contains: any value from .env,
     android/local.properties or ~/.config/cardscout/secrets/*, any redact pattern, or a token-shaped string.
Values are never printed.
"""
import json
import re
import shutil
import subprocess
import sys
import tarfile
import io
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS_DIR = Path.home() / ".config/cardscout/secrets"
TOKEN_RE = re.compile(
    r"[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}"  # Telegram bot token
    r"|sk-ant-(?!test)[A-Za-z0-9_-]{16,}"  # Anthropic key / OAuth token
    r"|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|v\^1\.1#[A-Za-z0-9#^_=-]{20,}"  # eBay user token
    r"|AR\|[0-9]{10,}\|[0-9a-f]{20,}"  # Meta wearables client token
    r"|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"  # JWT
)


def load_rules() -> tuple[list[str], list[tuple[re.Pattern, str]]]:
    excludes, replaces = [], []
    f = ROOT / ".public-redact"
    if not f.exists():
        sys.exit(".public-redact is missing (git-ignored list of excludes and replacements)")
    for line in f.read_text().splitlines():
        if line.startswith("exclude "):
            excludes.append(line[8:].strip())
        elif line.startswith("replace "):
            pat, _, rep = line[8:].partition("\t")
            replaces.append((re.compile(pat), rep))
    return excludes, replaces


def secret_values() -> list[str]:
    """Every configured secret value (8+ chars) this machine knows about, for the leak check."""
    vals = []
    for f in (ROOT / ".env", ROOT / "android/local.properties"):
        if f.exists():
            for line in f.read_text().splitlines():
                k, sep, v = line.partition("=")
                v = v.strip().strip('"')
                if sep and not k.startswith("#") and len(v) >= 8 and not v.startswith(("$", "/", "http")) \
                        and re.search(r"(?i)pass|secret|token|key|chat|client|mwdat", k):
                    vals.append(v)
    if SECRETS_DIR.is_dir():
        for f in SECRETS_DIR.iterdir():
            text = f.read_text(errors="ignore").strip()
            try:
                stack = [json.loads(text)]
                while stack:
                    x = stack.pop()
                    if isinstance(x, dict):
                        stack += x.values()
                    elif isinstance(x, list):
                        stack += x
                    elif isinstance(x, str) and len(x) >= 12:
                        vals.append(x)
            except ValueError:
                if len(text) >= 8:
                    vals.append(text)
    return vals


def main() -> None:
    out = Path(sys.argv[1]).expanduser().resolve()
    ref = sys.argv[sys.argv.index("--ref") + 1] if "--ref" in sys.argv else "HEAD"
    excludes, replaces = load_rules()
    out.mkdir(parents=True, exist_ok=True)
    for p in out.iterdir():  # keep the public repo's own history
        if p.name != ".git":
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", ref], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        members = [m for m in t.getmembers() if not any(fnmatch(m.name, g) for g in excludes)]
        t.extractall(out, members=members, filter="data")
        dropped = len(t.getmembers()) - len(members)

    secrets = secret_values()
    problems = []
    for f in sorted(p for p in out.rglob("*") if p.is_file() and ".git" not in p.relative_to(out).parts):
        rel = f.relative_to(out)
        data = f.read_bytes()
        try:
            text = data.decode()
        except UnicodeDecodeError:
            text = None
        if text is not None:
            new = text
            for pat, rep in replaces:
                new = pat.sub(rep, new)
            if new != text:
                f.write_text(new)
            hay = new
        else:
            hay = data.decode("latin-1")
        if any(v in hay for v in secrets):
            problems.append(f"{rel}: contains a configured secret value")
        if TOKEN_RE.search(hay):
            problems.append(f"{rel}: contains a token-shaped string")
        if text is not None and any(pat.search(hay) for pat, _ in replaces):
            problems.append(f"{rel}: a redact pattern is still present")
    if problems:
        print("REFUSING: the export still holds sensitive data:\n  " + "\n  ".join(problems))
        sys.exit(1)
    n = sum(1 for p in out.rglob("*") if p.is_file() and ".git" not in p.relative_to(out).parts)
    print(f"exported {n} files from {ref} to {out} ({dropped} excluded, {len(replaces)} redactions, "
          f"checked against {len(secrets)} secret values): clean")


if __name__ == "__main__":
    main()
