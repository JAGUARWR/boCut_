"""Check the exact Vite bundle before freezing or distributing Studio."""
import json
import sys
from pathlib import Path


def verify_dist(root: Path) -> None:
    root = root.resolve()
    html = (root / "index.html").read_text(encoding="utf-8")
    manifest = json.loads((root / ".vite" / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest.get("index.html", {})
    if not entry.get("isEntry") or entry.get("file", "") not in html:
        raise ValueError("index.html does not match the Vite manifest")
    for item in manifest.values():
        for key in (*item.get("imports", []), *item.get("dynamicImports", [])):
            if key not in manifest:
                raise ValueError(f"Unknown Vite import {key}")
        for name in (item["file"], *item.get("css", []), *item.get("assets", [])):
            target = (root / name).resolve()
            if not target.is_relative_to(root) or not target.is_file() or not target.stat().st_size:
                raise ValueError(f"Invalid or missing web asset {name}")


    referenced = {
        item["file"]
        for item in manifest.values()
        if isinstance(item, dict) and item.get("file")
    }
    for item in manifest.values():
        if not isinstance(item, dict):
            continue
        referenced.update(item.get("css", []))
        referenced.update(item.get("assets", []))
    # Ленивые чанки и ассеты должны присутствовать и не быть осиротевшими
    # после пересборки (иначе старые хеши остаются в dist и раздувают установщик).
    text_sources = []
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".js", ".css", ".html"}:
            try:
                text_sources.append(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
    combined = "\n".join(text_sources)
    assets_dir = root / "assets"
    if assets_dir.is_dir():
        for path in assets_dir.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel in referenced or path.name in combined:
                continue
            raise ValueError(f"Orphan web asset not referenced by build: {rel}")


if __name__ == "__main__":
    verify_dist(Path(sys.argv[1]))
    print("Vite bundle OK")
