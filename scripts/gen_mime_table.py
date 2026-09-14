"""Generate waha_cli/data/mime_extensions.json from an upstream mime-db checkout.

WAHA 2026.8.2 names stored media files with mime-types 2.1.35 `extension()`,
which depends on mime-db 1.52.0 (see WAHA's yarn.lock). `extension()` returns
the FIRST entry of `db[type].extensions`, for types that have any.

Usage (inside the venv):
    git clone --depth 1 --branch v1.52.0 https://github.com/jshttp/mime-db /tmp/mime-db-1.52.0
    .venv/bin/python scripts/gen_mime_table.py /tmp/mime-db-1.52.0
"""

import json
import subprocess
import sys
from pathlib import Path

EXPECTED_VERSION = "1.52.0"
OUT = Path(__file__).resolve().parent.parent / "waha_cli" / "data" / "mime_extensions.json"


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    checkout = Path(argv[1])
    package = json.loads((checkout / "package.json").read_text(encoding="utf-8"))
    if package.get("name") != "mime-db" or package.get("version") != EXPECTED_VERSION:
        print(f"expected mime-db {EXPECTED_VERSION}, got {package.get('name')} {package.get('version')}", file=sys.stderr)
        return 1
    try:
        commit = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None

    db = json.loads((checkout / "db.json").read_text(encoding="utf-8"))
    # mime-types populateMaps(): extensions[type] = db[type].extensions, only when non-empty.
    first_ext = {t: v["extensions"][0] for t, v in db.items() if v.get("extensions")}
    table = {
        "generatedFrom": {
            "package": "mime-db",
            "version": package["version"],
            "repository": "https://github.com/jshttp/mime-db",
            "commit": commit,
            "consumer": "mime-types 2.1.35 extension() -> extensions[type][0]",
        },
        "map": dict(sorted(first_ext.items())),
    }
    OUT.write_text(json.dumps(table, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(f"wrote {len(first_ext)} types to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
