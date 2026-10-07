"""Package the built Windows directory and reproducible source, no downloads."""

from pathlib import Path
import shutil
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP = DIST / "RM-XTYF-JudgeSystem"


def zip_files(output, files):
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for file, relative in files:
            archive.write(file, relative.as_posix())


def main():
    if not (APP / "RM-XTYF-JudgeSystem.exe").exists():
        raise SystemExit("Run scripts/build.ps1 first")
    for name in ("docs", "scenarios"):
        shutil.copytree(ROOT / name, APP / name, dirs_exist_ok=True)
    shutil.copy2(ROOT / "README.md", APP / "README.md")
    windows_zip = DIST / "RM-XTYF-JudgeSystem-Windows-x64.zip"
    zip_files(windows_zip, ((p, p.relative_to(DIST)) for p in sorted(APP.rglob("*")) if p.is_file()))
    folders = ("rm_judge_sim", "scenarios", "tests", "docs", "scripts")
    source = [ROOT / name for name in ("README.md", ".gitignore", "launcher.py", "pyproject.toml",
                                      "requirements.txt", "requirements-dev.txt")]
    for folder in folders:
        source.extend(p for p in (ROOT / folder).rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"))
    source_zip = DIST / "RM-XTYF-JudgeSystem-Source.zip"
    zip_files(source_zip, ((p, Path("RM-XTYF-JudgeSystem") / p.relative_to(ROOT)) for p in sorted(source)))
    for file in (windows_zip, source_zip):
        print(f"{file}: {file.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
