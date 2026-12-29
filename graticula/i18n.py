"""The plugin's words in the language QGIS runs in. English is in the code; the others are in words.json."""

from __future__ import annotations

import json
from pathlib import Path

from qgis.core import QgsApplication

_all = json.loads((Path(__file__).parent / "words.json").read_text(encoding="utf-8"))


def tr(text: str, **values) -> str:
    said = _all.get(QgsApplication.locale().split("_")[0], {}).get(text, text)
    return said.format(**values) if values else said
