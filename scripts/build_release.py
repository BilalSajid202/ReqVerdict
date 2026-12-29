"""Build the offline release folder and its archive (IF-05).

    python scripts/build_release.py [--runner-image reqverdict-runner:3.12]

Needs the development tools once, on a connected computer. Nothing is published. The result installs without a network.
"""

from __future__ import annotations

import argparse
import email.parser
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from reqverdict import __version__  # noqa: E402

PLATFORM_ONLY = {"colorama": 'sys_platform == "win32"'}


def run(*command: str, cwd: pathlib.Path = ROOT, shell: bool = False) -> None:
    subprocess.run(command if not shell else " ".join(command), cwd=cwd, check=True, shell=shell)


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wheel_metadata(path: pathlib.Path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        meta = email.parser.Parser().parsestr(archive.read(next(n for n in names if n.endswith(".dist-info/METADATA"))).decode())
        licenses = [(n.rsplit("/", 1)[1], archive.read(n).decode("utf-8", "replace")) for n in names
                    if ".dist-info/" in n and any(w in n.rsplit("/", 1)[1].upper() for w in ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")) and not n.endswith("/")]
    return meta, licenses


def lock(wheels: pathlib.Path, *, own: bool = True) -> str:
    lines = ["# Exact versions and digests. Install with: pip install --no-index --find-links wheels --require-hashes -r requirements.lock"]
    for path in sorted(wheels.glob("*.whl")):
        meta, _ = wheel_metadata(path)
        name = meta["Name"].lower().replace("_", "-")
        if name == "reqverdict" and not own:
            continue
        marker = f" ; {PLATFORM_ONLY[name]}" if name in PLATFORM_ONLY else ""
        lines.append(f"{name}=={meta['Version']}{marker} --hash=sha256:{sha256(path)}")
    return "\n".join(lines) + "\n"


def notices(wheels: pathlib.Path) -> str:
    parts = ["# Third-party notices\n\nThe offline bundle contains these unmodified packages. The VS Code extension contains no third-party code.\n"]
    for path in sorted(wheels.glob("*.whl")):
        meta, licenses = wheel_metadata(path)
        if meta["Name"].lower() == "reqverdict":
            continue
        if not licenses:
            raise SystemExit(f"{path.name} contains no license text. Add it before you distribute the bundle.")
        kind = meta["License-Expression"] or next((c.split("::")[-1].strip() for c in meta.get_all("Classifier", []) if c.startswith("License ::")), None) or meta["License"] or "see text"
        parts.append(f"\n## {meta['Name']} {meta['Version']}\n\nLicense: {kind}\n")
        parts += [f"\n{name}:\n\n```text\n{text.strip()}\n```\n" for name, text in licenses]
    return "".join(parts)


def archive(folder: pathlib.Path, target: pathlib.Path) -> None:
    """Fixed order and times, so equal content gives an equal archive."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(f"{folder.name}/{path.relative_to(folder).as_posix()}", (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            out.writestr(info, path.read_bytes())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner-image", help="also save this local image, about 50 MB compressed")
    o = parser.parse_args()
    name = f"reqverdict-{__version__}"
    out = ROOT / "dist" / name
    if out.exists():
        shutil.rmtree(out)  # Only this script writes here.
    wheels = out / "wheels"
    wheels.mkdir(parents=True)
    environment = os.environ | {"SOURCE_DATE_EPOCH": "1767225600"}
    subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", str(wheels), str(ROOT)], check=True, env=environment, stdout=subprocess.DEVNULL)
    pins = ["openpyxl==3.1.5", "et_xmlfile==2.0.0", "colorama==0.4.6", *(ROOT / "runner-image" / "requirements.txt").read_text().split()]
    run(sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary", ":all:", "--dest", str(wheels), *pins)
    (out / "requirements.lock").write_text(lock(wheels), "utf-8", newline="\n")
    text = notices(wheels)
    (out / "THIRD_PARTY_NOTICES.md").write_text(text, "utf-8", newline="\n")

    extension = ROOT / "extension"
    run("npm", "run", "build", "--silent", cwd=extension, shell=os.name == "nt")
    run("npx", "--no-install", "vsce", "package", "--no-dependencies", "--out", str(out / f"reqverdict-vscode-{__version__}.vsix"), cwd=extension, shell=os.name == "nt")

    skip = shutil.ignore_patterns("__pycache__", ".pytest_cache", ".reqverdict", "reports", "*.pyc")
    shutil.copytree(ROOT / "src/reqverdict/schemas", out / "schemas", ignore=skip)
    shutil.copytree(ROOT / "src/reqverdict/skills/assets/claude", out / "skills/.claude/skills")
    shutil.copytree(ROOT / "src/reqverdict/skills/assets/codex", out / "skills/.agents/skills")
    shutil.copytree(ROOT / "src/reqverdict/ai", out / "adapter-source/ai", ignore=skip)
    shutil.copytree(ROOT / "examples/discount", out / "examples/discount", ignore=skip)
    shutil.copytree(ROOT / "runner-image", out / "runner-image")
    for page in ("INSTALL", "GUIDE", "SUPPORT", "RECOVERY", "ACCEPTANCE", "PILOT"):
        (out / "docs").mkdir(exist_ok=True)
        shutil.copy(ROOT / "docs" / f"{page}.md", out / "docs")
    shutil.copy(ROOT / "docs/INSTALL.md", out / "INSTALL.md")
    shutil.copy(ROOT / "docs/qualification.json", out / "docs")
    shutil.copy(ROOT / "CHANGELOG.md", out)
    shutil.copy(ROOT / "LICENSE", out)
    shutil.copytree(ROOT / "docs/sample-report", out / "docs/sample-report")
    if o.runner_image:
        run("docker", "save", "--output", str(out / "runner-image" / "image.tar"), o.runner_image)

    files = sorted(p for p in out.rglob("*") if p.is_file())
    (out / "SHA256SUMS").write_text("".join(f"{sha256(p)}  {p.relative_to(out).as_posix()}\n" for p in files), "utf-8", newline="\n")
    target = out.parent / f"{name}-offline.zip"
    archive(out, target)
    print(f"{target.relative_to(ROOT)}  {target.stat().st_size} bytes  sha256 {sha256(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
