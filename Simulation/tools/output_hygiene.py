"""Output hygiene: retire old verify-* output directories to _待刪除/.

Usage (CLI):
    py -B Simulation\\tools\\output_hygiene.py [--keep 1] [--apply]
        [--outputs Simulation/outputs] [--trash-root <repo>/_待刪除]

Without --apply, only lists what would be moved.
With --apply, moves old directories and appends to 清單.md.

NEVER deletes any file; only moves via shutil.move.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# 名稱正規表示式：^verify-<name>-<ts>$
_PATTERN = re.compile(
    r"^verify-(?P<name>.+)-(?P<ts>\d{8}T\d{6}|\d{8}-\d{6})$"
)


def _normalise_ts(ts: str) -> str:
    """Return a comparable timestamp string (digits only, length 14)."""
    return ts.replace("-", "").replace("T", "")


def retire(
    outputs_dir: str | Path,
    trash_root: str | Path,
    keep: int = 1,
    apply: bool = False,
) -> dict:
    """Retire old verify-* directories, keeping the newest `keep` per name.

    Parameters
    ----------
    outputs_dir:
        Directory containing verify-* output folders.
    trash_root:
        Root of the trash area (e.g. repo/_待刪除).
        Directories are moved to trash_root/Simulation/outputs/<name>.
        The manifest 清單.md is written at trash_root/清單.md.
    keep:
        How many newest directories to keep per verify name.
    apply:
        If False (dry-run), nothing is moved and nothing is written.
        If True, moves are performed and 清單.md is updated.

    Returns
    -------
    dict with keys:
        moved         – list of directory names moved
        skipped_locked – list of directory names skipped (had run.lock)
        kept          – list of directory names kept in outputs
    """
    outputs_dir = Path(outputs_dir)
    trash_root = Path(trash_root)
    trash_sim_out = trash_root / "Simulation" / "outputs"

    # --- Scan outputs_dir ---
    groups: dict[str, list[tuple[str, Path]]] = {}  # name -> [(normalised_ts, path)]
    skipped_locked: list[str] = []

    for entry in sorted(outputs_dir.iterdir()):
        if not entry.is_dir():
            continue
        m = _PATTERN.match(entry.name)
        if not m:
            continue
        # Check for run.lock
        if (entry / "run.lock").exists():
            skipped_locked.append(entry.name)
            continue
        name = m.group("name")
        ts_norm = _normalise_ts(m.group("ts"))
        groups.setdefault(name, []).append((ts_norm, entry))

    # --- Decide what to move ---
    to_move: list[Path] = []
    to_keep: list[str] = []

    for name, entries in groups.items():
        # Sort by normalised timestamp descending (newest first)
        entries.sort(key=lambda x: x[0], reverse=True)
        for i, (_, path) in enumerate(entries):
            if i < keep:
                to_keep.append(path.name)
            else:
                to_move.append(path)

    if apply:
        # --- Pre-flight conflict check (all or nothing) ---
        conflicts: list[str] = []
        for src in to_move:
            dst = trash_sim_out / src.name
            if dst.exists():
                conflicts.append(src.name)
        if conflicts:
            raise FileExistsError(
                f"Destination already exists in trash for: {conflicts}; "
                "nothing was moved."
            )

        # --- Move ---
        trash_sim_out.mkdir(parents=True, exist_ok=True)
        moved_names: list[str] = []
        for src in to_move:
            dst = trash_sim_out / src.name
            import shutil
            shutil.move(str(src), str(dst))
            moved_names.append(src.name)
            print(f"  [{len(moved_names)}/{len(to_move)}] {src.name} → _待刪除/Simulation/outputs/{src.name}")

        # --- Append to 清單.md ---
        if moved_names:
            manifest_path = trash_root / "清單.md"
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            lines: list[str] = []

            if not manifest_path.exists():
                lines.append("# 待刪除清單")
                lines.append("")

            section = [
                f"## {now_str} — 舊的 verify 輸出（每類保留最新 {keep} 份）",
            ]
            for name in moved_names:
                section.append(
                    f"- `Simulation/outputs/{name}` → `_待刪除/Simulation/outputs/{name}`"
                )
            section.append(f"共 {len(moved_names)} 項。")

            content = "\n".join(section) + "\n"

            # Write with LF line endings, UTF-8 no BOM
            if not manifest_path.exists():
                manifest_path.write_text(
                    "\n".join(lines) + content, encoding="utf-8", newline="\n"
                )
            else:
                existing = manifest_path.read_text(encoding="utf-8")
                manifest_path.write_text(
                    existing + "\n" + content, encoding="utf-8", newline="\n"
                )

        return {
            "moved": [p.name for p in to_move],
            "skipped_locked": skipped_locked,
            "kept": to_keep,
        }
    else:
        # Dry-run: print what would be moved
        if to_move:
            print(f"Would move {len(to_move)} director(ies):")
            for p in to_move:
                print(f"  {p.name}")
        else:
            print("Nothing to move.")
        return {
            "moved": [],
            "skipped_locked": skipped_locked,
            "kept": to_keep,
        }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Retire old verify-* output directories to trash."
    )
    parser.add_argument(
        "--keep", type=int, default=1, help="Number of newest copies to keep per name."
    )
    parser.add_argument(
        "--apply", action="store_true", help="Actually move directories."
    )
    parser.add_argument(
        "--outputs",
        type=Path,
        default=Path("Simulation/outputs"),
        help="Outputs directory (default: Simulation/outputs).",
    )
    parser.add_argument(
        "--trash-root",
        type=Path,
        default=None,
        help="Trash root (default: repo root/_待刪除).",
    )
    args = parser.parse_args()

    outputs_dir = args.outputs.resolve()
    if args.trash_root is None:
        # Repo root is two levels above Simulation/tools
        repo_root = Path(__file__).resolve().parents[2]
        trash_root = repo_root / "_待刪除"
    else:
        trash_root = args.trash_root.resolve()

    result = retire(outputs_dir, trash_root, keep=args.keep, apply=args.apply)

    if not args.apply:
        print("(Dry-run; use --apply to perform moves.)")
    else:
        moved = result.get("moved", [])
        print(f"Moved {len(moved)} director(ies).")
        locked = result.get("skipped_locked", [])
        if locked:
            print(f"Skipped (run.lock): {locked}")


if __name__ == "__main__":
    main()
