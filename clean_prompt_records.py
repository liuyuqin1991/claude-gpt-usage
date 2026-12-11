"""Conservatively audit daily prompt snapshots; apply only with a backup directory."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import shutil

import app


ENTRY_RE = re.compile(r"^## (\d+)\. (\d{2}:\d{2})\n\n", re.MULTILINE)


def entries(text):
    matches = list(ENTRY_RE.finditer(text))
    return [
        (match[1], match[2], text[match.end():matches[i + 1].start()
                                if i + 1 < len(matches) else len(text)])
        for i, match in enumerate(matches)
    ]


def displayed(text):
    if len(text) > app.PROMPT_MAX_CHARS:
        text = text[:app.PROMPT_MAX_CHARS].rstrip() + "…"
    return text.strip()


def provenance(cache_path):
    """Read session metadata, never infer authorship from SDK/exec alone."""
    if not cache_path.exists():
        return {}
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    index = defaultdict(list)
    for filename, cached in cache.get("files", {}).items():
        prompts = cached["data"].get("prompts", [])
        if not prompts or not any(p["source"] == "codex" for p in prompts):
            continue
        session_reason = None
        try:
            with open(filename, encoding="utf-8") as f:
                for i, line in enumerate(f):
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("type") == "session_meta":
                        session_reason = app.codex_automation_reason(record.get("payload") or {})
                        break
                    if i >= 20:
                        break
        except OSError:
            pass
        for prompt in prompts:
            text = prompt["text"]
            reason = app.automated_prompt_reason(text) or session_reason
            key = (prompt["source"], prompt["ts"], displayed(text))
            index[key].append(reason)
    return index


def audit(root, provenance_index):
    plans = []
    for path in sorted(root.glob("*/prompt-*.md")):
        original = path.read_text(encoding="utf-8")
        rows = entries(original)
        if not rows:
            continue
        kept, removed = [], []
        # Identical rows can have both a human original and an inherited copy.
        used = Counter()
        source = path.stem.removeprefix("prompt-")
        for number, time, body in rows:
            reason = app.automated_prompt_reason(body)
            key = (source, f"{path.parent.name} {time}", body.strip())
            candidates = provenance_index.get(key, [])
            if not reason and candidates:
                # Keep all known human instances before removing copied instances.
                ordered = sorted(candidates, key=lambda value: value is not None)
                occurrence = used[key]
                used[key] += 1
                if occurrence < len(ordered):
                    reason = ordered[occurrence]
            if reason:
                removed.append({"number": number, "time": time, "reason": reason,
                                "text": body.strip()})
            else:
                kept.append((time, body))
        if not removed:
            continue
        header = original[:ENTRY_RE.search(original).start()]
        header = re.sub(r"(> 共 )\d+( 条)",
                        lambda m: f"{m[1]}{len(kept)}{m[2]}", header, count=1)
        cleaned = header + "".join(
            f"## {i}. {time}\n\n{body}" for i, (time, body) in enumerate(kept, 1)
        )
        assert [(t, b) for _, t, b in entries(cleaned)] == kept
        plans.append({"path": path, "before": len(rows), "after": len(kept),
                      "removed": removed, "original": original, "cleaned": cleaned})
    return plans


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    if args.apply and args.backup_dir is None:
        parser.error("--apply requires --backup-dir")
    root = Path(app.PROMPTS_DIR)
    plans = audit(root, provenance(Path(app.CACHE_PATH)))
    reasons = Counter(row["reason"] for plan in plans for row in plan["removed"])
    print(json.dumps({"files": len(plans), "removed": sum(reasons.values()),
                      "reasons": reasons}, ensure_ascii=False))
    for plan in plans:
        print(f"{plan['path'].relative_to(root)}: {plan['before']} -> {plan['after']}")
    if not args.apply:
        return
    args.backup_dir.mkdir(parents=True, exist_ok=False)
    manifest = []
    for plan in plans:
        relative = plan["path"].relative_to(root)
        backup = args.backup_dir / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plan["path"], backup)
        with plan["path"].open("w", encoding="utf-8", newline="") as f:
            f.write(plan["cleaned"])
        manifest.append({"path": str(relative), "before": plan["before"],
                         "after": plan["after"], "removed": plan["removed"]})
    (args.backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Backup and deletion manifest: {args.backup_dir}")


if __name__ == "__main__":
    main()
