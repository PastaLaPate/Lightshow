#!/usr/bin/env python3
"""Format templated QSS files (string.Template placeholders) with Prettier.

Prettier's CSS parser rejects `${name}` placeholders, so they are swapped for
valid CSS words, the text is formatted, and the placeholders are restored.

Usage:
    python scripts/format_theme.py                 # format the default theme.qss
    python scripts/format_theme.py a.qss b.qss     # format specific files
    python scripts/format_theme.py --check         # exit 1 if a file would change
"""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILES = [ROOT / "src/lightshow/gui/assets/theme.qss"]

BRACED = re.compile(r"\$\{(\w+)\}")
BARE = re.compile(r"\$(\w+)")
BRACED_BACK = re.compile(r"__TPLB_(\w+?)__")
BARE_BACK = re.compile(r"__TPL_(\w+?)__")


def mask(text: str) -> str:
    # Braced first, so `${x}px` can't be read as the bare `$x` followed by `px`.
    text = BRACED.sub(r"__TPLB_\1__", text)
    return BARE.sub(r"__TPL_\1__", text)


def unmask(text: str) -> str:
    text = BRACED_BACK.sub(lambda m: "${" + m.group(1) + "}", text)
    return BARE_BACK.sub(lambda m: "$" + m.group(1), text)


def prettier_cmd() -> list[str]:
    if shutil.which("prettier"):
        return ["prettier"]
    if shutil.which("npx"):
        return ["npx", "--yes", "prettier"]
    sys.exit("error: neither `prettier` nor `npx` found in PATH")


def space_rules(text: str) -> str:
    """Prettier keeps existing blank lines but never adds any: put one after every top-level `}`."""
    return re.sub(r"^}\n(?=\S)", "}\n\n", text, flags=re.MULTILINE)


def format_text(text: str, path: Path, blank_lines: bool = True) -> str:
    if "__TPL_" in text or "__TPLB_" in text:
        sys.exit(f"error: {path} already contains a reserved __TPL_ token")
    # A fake .css path next to the real file lets Prettier pick up .prettierrc.
    result = subprocess.run(
        [*prettier_cmd(), "--stdin-filepath", str(path.with_suffix(".css"))],
        input=mask(text),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(f"prettier failed on {path}:\n{result.stderr}")
    out = space_rules(result.stdout) if blank_lines else result.stdout
    return unmask(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "files", nargs="*", type=Path, help="QSS files (default: theme.qss)"
    )
    ap.add_argument(
        "--no-blank-lines",
        action="store_true",
        help="don't add blank lines between rules",
    )
    ap.add_argument(
        "--check", action="store_true", help="don't write, exit 1 if changes needed"
    )
    args = ap.parse_args()

    changed = False
    for path in args.files or DEFAULT_FILES:
        path = path.resolve()
        original = path.read_text(encoding="utf-8")
        formatted = format_text(original, path, not args.no_blank_lines)
        if formatted == original:
            print(f"ok         {path}")
            continue
        changed = True
        if args.check:
            print(f"would fix  {path}")
        else:
            path.write_text(formatted, encoding="utf-8")
            print(f"formatted  {path}")

    return 1 if (changed and args.check) else 0


if __name__ == "__main__":
    sys.exit(main())
