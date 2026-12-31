from __future__ import annotations

from pathlib import Path
from typing import Protocol


class Parser(Protocol):
    def parse(self, path: Path) -> str:
        """Parse one supported file and return Markdown."""
        ...
