"""Every script that prints must print UTF-8, whatever the console's encoding.

Page titles, article text and paths can hold characters a Windows console
encoding (cp1252) lacks; printing one raises UnicodeEncodeError, sometimes
after the script has already written its file.

One child process starts with cp1252 streams, imports each script in turn with
fresh streams, and reports the ones whose stdout is still not UTF-8. Importing
counts guards inherited from a shared module (`_log_writer`). Scripts that set
the encoding inside a function instead of at import are accepted on sight of a
`reconfigure(encoding="utf-8"` call.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


SCRIPTS = _scripts_dir()

PROBE = r"""
import importlib, io, os, sys
scripts, names = sys.argv[1], sys.argv[2:]
sys.path.insert(0, scripts)
real, keep, bad = sys.stdout, [], []
for name in names:
    # Forget the other scripts, so a shared module's guard runs again.
    for key, mod in list(sys.modules.items()):
        if os.path.dirname(os.path.abspath(getattr(mod, "__file__", None) or "")) == scripts:
            del sys.modules[key]
    sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    sys.stderr = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    keep.append((sys.stdout, sys.stderr))
    try:
        importlib.import_module(name)
        enc = sys.stdout.encoding
    except BaseException as e:
        enc = f"import failed: {type(e).__name__}: {e}"
    keep.append(sys.stdout)
    if enc.lower().replace("-", "") != "utf8":
        bad.append(f"{name} ({enc})")
sys.stdout, sys.stderr = real, sys.__stderr__
print("\n".join(ascii(b) for b in bad))
"""


class ConsoleEncodingTests(unittest.TestCase):
    def test_every_printing_script_uses_utf8(self):
        names = []
        for f in sorted(SCRIPTS.glob("*.py")):
            src = f.read_text(encoding="utf-8")
            if "print(" in src and '    sys.stdout.reconfigure(encoding="utf-8"' not in src \
                    and 'stream.reconfigure(encoding="utf-8"' not in src:
                names.append(f.stem)
        self.assertTrue(names)  # the inherited-guard scripts are always here
        r = subprocess.run(
            [sys.executable, "-c", PROBE, str(SCRIPTS), *names], capture_output=True, text=True,
            env={**os.environ, "PYTHONUTF8": "0", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split("\n")[:-1] if r.stdout.strip() else [], [],
                         "add the UTF-8 stdout guard after the imports of these scripts")


if __name__ == "__main__":
    unittest.main()
