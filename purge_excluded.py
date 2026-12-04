"""Remove excluded dates from project archives and generated snapshots."""
import json
import os
import re
import shutil
from pathlib import Path

import app


def purge():
    root = Path(app.ARCHIVE_DIR).parent
    removed = 0
    changed = 0
    for path in Path(app.ARCHIVE_DIR).rglob("*.jsonl"):
        tmp = path.with_name(path.name + ".purge-tmp")
        count = 0
        with path.open(encoding="utf-8") as src, tmp.open(
            "w", encoding="utf-8", newline=""
        ) as dst:
            for line in src:
                try:
                    entry = json.loads(line)
                except ValueError:
                    dst.write(line)
                    continue
                if app.excluded_entry(entry):
                    count += 1
                else:
                    dst.write(line)
        if count:
            os.replace(tmp, path)
            removed += count
            changed += 1
        else:
            tmp.unlink()

    # Snapshots can be regenerated; keep only rows belonging to retained dates.
    for name in ("use.md", "model.md", "use.md.bak", "model.md.bak"):
        path = root / name
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = []
        for line in lines:
            match = re.match(r"\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if not match or match.group(1) not in app.EXCLUDED_DATES:
                kept.append(line)
        if kept != lines:
            with path.open("w", encoding="utf-8", newline="") as f:
                f.writelines(kept)

    prompts_root = Path(app.PROMPTS_DIR).resolve()
    for day in app.EXCLUDED_DATES:
        path = (prompts_root / day).resolve()
        if path.parent != prompts_root:
            raise ValueError("Excluded date must be a direct child of prompts")
        if path.is_dir():
            shutil.rmtree(path)
    cache = Path(app.CACHE_PATH)
    if cache.exists():
        cache.unlink()
    data = app.load_data()
    assert not any(row["date"] in app.EXCLUDED_DATES for row in data["daily"])
    assert not any(row["ts"][:10] in app.EXCLUDED_DATES for row in data["prompts"])
    print(f"Purged {removed} archive records in {changed} files; regenerated cache and dashboard.")
    print(f"Retained {len(data['daily'])} days and {len(data['prompts'])} prompts.")


if __name__ == "__main__":
    purge()
