"""Sandbox entrypoint: surface the bind receipt, nothing else.

The live Carry Compass bot is python/main.py and runs on the entrant's
own infrastructure against predicted.gg. This offline program only
copies PREDICTED.json (the signed bind-by-receipt order that ties this
entry to its predicted.gg agent) from /bot to /output, byte for byte.
"""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    source = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json"
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"cannot copy PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
