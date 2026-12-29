"""The English texts in the plugin, and those that words.json has no Turkish for (or has and nobody uses).

    python scripts/words.py
"""
import ast
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "graticula"
#: Texts that reach tr() through a name: every string in these places counts.
TABLES = {"STEPS", "ACCESS"}


def texts() -> set[str]:
    found = set()
    for file in HERE.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args:
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                plain = isinstance(node.args[0], ast.Constant) and file.name == "symbols.py"
                if name in ("tr", "note") or (name == "append" and plain):
                    found |= {n.value for n in ast.walk(node.args[0]) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in TABLES:
                found |= {n.value for n in ast.walk(node.value) if isinstance(n, ast.Constant) and " " in str(n.value) or
                          isinstance(n, ast.Constant) and str(n.value).endswith(("…",)) or isinstance(n, ast.Constant) and n.value == "Everyone"}
    return {t for t in found if len(t) > 3 and t not in ("pointCluster", "pointDisplacement", "mergedFeatureRenderer")}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    have = json.loads((HERE / "words.json").read_text(encoding="utf-8")).get("tr", {})
    print("\n".join(["missing: " + t for t in sorted(texts() - set(have))] + ["unused: " + t for t in sorted(set(have) - texts())]) or "complete")
