"""Install the portable /ttt skill into Claude, Antigravity, Codex, or Cursor workspaces."""

from __future__ import annotations

import shutil
from pathlib import Path

HOST_TARGETS: dict[str, Path] = {
    "claude": Path(".claude") / "skills" / "ttt",
    "antigravity": Path(".agents") / "skills" / "ttt",
    "codex": Path(".codex") / "skills" / "ttt",
    "cursor": Path(".cursor") / "skills" / "ttt",
}


def find_skill_source() -> Path:
    """Locate bundled skill directory (`skills/ttt` in gh or `skill` in raw checkout)."""
    here = Path(__file__).resolve()
    candidates = [
        Path.cwd() / "skills" / "ttt",
        Path.cwd() / "skill",
    ]
    for parent in here.parents:
        candidates.append(parent / "skills" / "ttt")
        candidates.append(parent / "skill")
    for cand in candidates:
        if (cand / "SKILL.md").is_file():
            return cand
    raise FileNotFoundError("Could not locate bundled SKILL.md for install-host.")


def install_for_host(host: str, workspace: Path, *, dry_run: bool = False) -> Path:
    """Copy portable skill directory into the host's skill directory inside workspace."""
    key = host.lower().strip()
    if key not in HOST_TARGETS:
        raise ValueError(f"Unsupported host '{host}'. Choose from: {', '.join(sorted(HOST_TARGETS))}")

    src = find_skill_source()
    dest = workspace.resolve() / HOST_TARGETS[key]
    if not dry_run:
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            src,
            dest,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
        )
    return dest
