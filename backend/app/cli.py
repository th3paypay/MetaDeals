"""Admin CLI:
  python -m app.cli create-token "Pixel 9"
  python -m app.cli list-tokens
  python -m app.cli claude-check     live test of Claude via the CLI on your subscription (text, JSON, image)"""

import asyncio
import sys

from sqlalchemy import select

from .config import get_settings
from .db import init_db, sessionmaker
from .models import ApiToken
from .security import create_api_token


async def _claude_check() -> int:
    import io
    import shutil
    import stat
    from pathlib import Path

    from PIL import Image, ImageDraw, ImageFont

    from .services import claude_cli

    s = get_settings()
    tok = Path(s.claude_cli_token_file)
    print(f"claude CLI: {shutil.which('claude') or 'NOT INSTALLED'}")
    if not tok.is_file() or not tok.read_text().strip():
        print(f"token: missing or empty at {tok} -> run scripts/claude-login.sh on the Spark")
        return 1
    mode = stat.S_IMODE(tok.stat().st_mode)
    print(f"token: present ({len(tok.read_text().strip())} chars, mode {mode:o}{'' if mode & 0o077 == 0 else ' WARNING: readable by others'})")
    env = claude_cli._env()
    print(f"child env: API key {'PRESENT (bad)' if 'ANTHROPIC_API_KEY' in env else 'stripped'}, "
          f"base URL {'PRESENT (bad)' if 'ANTHROPIC_BASE_URL' in env else 'stripped'}")
    ok = True
    try:
        r = await claude_cli.run("Reply with exactly the word OK and nothing else.", model="haiku", timeout=90)
        print(f"text  : {'PASS' if 'OK' in (r['text'] or '') else 'FAIL'} ({r['model']}, {r['secs']}s) -> {(r['text'] or '')[:40]!r}")
        ok &= "OK" in (r["text"] or "")
    except Exception as e:
        print(f"text  : FAIL {e}")
        return 1
    try:
        r = await claude_cli.run("What is 6 times 7?", model="haiku", timeout=90, schema={
            "type": "object", "properties": {"answer": {"type": "integer"}}, "required": ["answer"], "additionalProperties": False})
        good = (r["structured"] or {}).get("answer") == 42
        print(f"json  : {'PASS' if good else 'FAIL'} ({r['secs']}s) -> {r['structured']}")
        ok &= good
    except Exception as e:
        print(f"json  : FAIL {e}")
        ok = False
    img = Image.new("RGB", (900, 500), (250, 245, 230))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    d.text((60, 180), "CARD 042/198", fill=(20, 20, 20), font=font)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    try:
        r = await claude_cli.run("Read the text printed in this image.", image=buf.getvalue(), model=s.claude_cli_model,
                                 timeout=150, schema={"type": "object", "properties": {"text": {"type": "string"}},
                                                      "required": ["text"], "additionalProperties": False})
        txt = (r["structured"] or {}).get("text", "")
        good = "042/198" in txt.replace(" ", "")
        print(f"image : {'PASS' if good else 'FAIL'} ({r['model']}, {r['secs']}s, image via {r['image_mode']}) -> {txt!r}")
        ok &= good
    except Exception as e:
        print(f"image : FAIL {e}")
        ok = False
    print("Claude via your subscription is ready." if ok else "Some checks failed; see above.")
    return 0 if ok else 1


async def _main(argv: list[str]) -> int:
    if argv[:1] == ["claude-check"]:
        return await _claude_check()
    await init_db()
    async with sessionmaker()() as db:
        if argv[:1] == ["create-token"] and len(argv) >= 2:
            row, raw = await create_api_token(db, argv[1])
            base = get_settings().public_base_url.rstrip("/")
            print(f"token id: {row.id}\ntoken:    {raw}\npair url: {base}/sim/#token={raw}")
            return 0
        if argv[:1] == ["list-tokens"]:
            for t in (await db.execute(select(ApiToken))).scalars():
                print(t.id, t.prefix + "…", t.label, "revoked" if t.revoked else "active")
            return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
