"""Build the immutable runtime assets into the Python package.

The source tree keeps human-editable data, web, schema, documentation, and
sidecar sources at the repository root.  Wheels cannot depend on that layout,
so ``build_py`` copies the closed runtime set below ``hapa_language/_assets``.
Node dependencies are deliberately excluded; the pinned package lock remains
available for an operator-controlled ``npm ci`` instead of inflating the wheel
with platform-specific ``node_modules``.
"""

from pathlib import Path
import shutil

from setuptools import find_packages, setup
from setuptools.command.build_py import build_py as _build_py


ROOT = Path(__file__).resolve().parent
ASSET_ROOTS = {
    "bin",
    "data",
    "docs",
    "hapa-node.json",
    "outbox",
    "release",
    "schemas",
    "sidecar",
    "web",
}


def asset_manifest():
    rows = (ROOT / "package-assets.txt").read_text(encoding="utf-8").splitlines()
    if not rows or len(rows) != len(set(rows)):
        raise RuntimeError("package asset manifest must be non-empty and unique")
    selected = []
    for row in rows:
        relative = Path(row)
        source = ROOT / relative
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not relative.parts
            or relative.parts[0] not in ASSET_ROOTS
            or source.is_symlink()
            or not source.is_file()
        ):
            raise RuntimeError("package asset manifest contains an unsafe member")
        selected.append((relative, source))
    return selected


class build_py(_build_py):
    def run(self):
        super().run()
        destination = Path(self.build_lib) / "hapa_language" / "_assets"
        if destination.exists():
            shutil.rmtree(str(destination))
        destination.mkdir(parents=True)
        for relative, source in asset_manifest():
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(source), str(target))
            target.chmod(0o755 if relative.parts[0] == "bin" else 0o644)


setup(
    name="hapa-language",
    version="0.1.0",
    description="Local-first multilingual Meaning Cards for the Hapa ecosystem",
    long_description=(ROOT / "README.md").read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    author="Calder Wong",
    license="MIT",
    python_requires=">=3.9",
    packages=find_packages(include=("hapa_language", "hapa_language.*")),
    include_package_data=True,
    entry_points={"console_scripts": ["hapa-language=hapa_language.cli:main"]},
    cmdclass={"build_py": build_py},
)
