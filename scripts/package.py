"""Makes dist/graticula-<version>.zip, which QGIS installs with Plugins > Manage and Install Plugins > Install from ZIP.

    python scripts/package.py
"""
import configparser
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
meta = configparser.ConfigParser(interpolation=None)
meta.read(HERE / "graticula" / "metadata.txt", encoding="utf-8")
out = HERE / "dist" / f"graticula-{meta['general']['version']}.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for file in sorted((HERE / "graticula").iterdir()):
        if file.is_file():
            # One date for every file, so the same source gives the same package.
            z.writestr(zipfile.ZipInfo(f"graticula/{file.name}", (2026, 1, 1, 0, 0, 0)), file.read_bytes(), zipfile.ZIP_DEFLATED)
print(out, out.stat().st_size)
