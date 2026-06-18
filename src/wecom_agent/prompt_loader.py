from __future__ import annotations

from pathlib import Path


def load_prompt_template(base_dir: Path, relative_path: str) -> str:
    path = (base_dir / relative_path).resolve()
    return path.read_text(encoding="utf-8").strip()
