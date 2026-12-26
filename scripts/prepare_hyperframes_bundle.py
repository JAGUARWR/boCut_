"""Подготовка встроенного рантайма HyperFrames для Setup.exe / Update.exe.

Скрипт скачивает закреплённый портативный Node.js 22.19.0, ставит
`hyperframes@0.10.75`, облегчает бандл (оставляет node.exe + node_modules,
удаляя npm/npx, тесты, документацию, *.map, *.d.ts и кэши) и проверяет, что
`hyperframes render` реально работает после чистки.

Бинарники и node_modules не коммитятся в git: каталог вывода по умолчанию
`build_hyperframes/tools/hyperframes` находится в .gitignore.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# GitHub Actions на Windows запускает python без -X utf8 (stdout cp1252),
# поэтому русские сообщения логов не должны ронять подготовку бандла.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from core import hyperframes_manager as hf  # noqa: E402
from core import runtime  # noqa: E402

MANIFEST_NAME = hf.MANIFEST_NAME
PRUNE_DIR_NAMES = frozenset(
    {
        ".cache",
        ".github",
        ".npm",
        ".vscode",
        "__test__",
        "__tests__",
        "benchmark",
        "benchmarks",
        "cache",
        "coverage",
        "doc",
        "docs",
        "example",
        "examples",
        "node-gyp",
        "spec",
        "specs",
        "test",
        "tests",
    }
)
PRUNE_FILE_SUFFIXES = (
    ".md",
    ".markdown",
    ".map",
    ".tsbuildinfo",
    ".lcov",
    ".coverage",
    ".d.ts",
)
PRUNE_FILE_NAMES = frozenset(
    {
        ".package-lock.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
    }
)


def _dir_size(path: Path) -> tuple[int, int]:
    files = 0
    total = 0
    if not path.exists():
        return files, total
    for item in path.rglob("*"):
        try:
            if item.is_file():
                files += 1
                total += item.stat().st_size
        except OSError:
            continue
    return files, total


def _is_test_file(name: str) -> bool:
    low = name.lower()
    return ".test." in low or ".spec." in low or low.endswith((".test.js", ".test.mjs"))


def prune_bundle(root: Path | str, *, log: Any = None) -> dict[str, Any]:
    """Облегчает уже установленный рантайм, не делая сетевых запросов."""
    root_path = Path(root)
    before_files, before_bytes = _dir_size(root_path)
    removed_dirs = 0
    removed_files = 0
    removed_bytes = 0

    def _rm(path: Path) -> None:
        nonlocal removed_dirs, removed_files, removed_bytes
        try:
            if path.is_dir():
                _, sz = _dir_size(path)
                shutil.rmtree(path)
                removed_dirs += 1
                removed_bytes += sz
            elif path.exists():
                sz = path.stat().st_size
                path.unlink()
                removed_files += 1
                removed_bytes += sz
        except OSError:
            pass

    # 1) Node.js: для рендера нужен только node.exe (npm/npx не нужны).
    node_dir = root_path / "node"
    if node_dir.is_dir():
        for child in list(node_dir.iterdir()):
            if child.name.lower() != "node.exe":
                _rm(child)

    # 2) Runtime: оставляем node_modules + manifest, убираем package-lock и мусор.
    runtime_dir = root_path / "runtime"
    if runtime_dir.is_dir():
        for child in list(runtime_dir.iterdir()):
            if child.name.lower() != "node_modules":
                _rm(child)

    modules = runtime_dir / "node_modules" if runtime_dir.is_dir() else root_path / "node_modules"
    if modules.is_dir():
        # Верхнеуровневые ненужные каталоги/кэши.
        for name in ("npm", "npx", ".bin", ".cache", ".npm", "corepack"):
            cand = modules / name
            if cand.exists():
                _rm(cand)
        # Снизу вверх: тестовые/документационные каталоги и лишние файлы.
        for item in sorted(modules.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            try:
                if not item.exists():
                    continue
            except OSError:
                continue
            name = item.name
            low = name.lower()
            if item.is_dir():
                if low in PRUNE_DIR_NAMES:
                    _rm(item)
                continue
            if (
                low in PRUNE_FILE_NAMES
                or low.endswith(PRUNE_FILE_SUFFIXES)
                or _is_test_file(low)
            ):
                _rm(item)

    # 3) Скачанные архивы/кэши установки в корне бандла.
    for name in ("downloads", "npm-cache", "node_extract", ".cache"):
        cand = root_path / name
        if cand.exists():
            _rm(cand)

    after_files, after_bytes = _dir_size(root_path)
    stats = {
        "before_files": before_files,
        "before_bytes": before_bytes,
        "after_files": after_files,
        "after_bytes": after_bytes,
        "removed_files": removed_files,
        "removed_dirs": removed_dirs,
        "removed_bytes": removed_bytes,
    }
    if log:
        log(
            f"Бандл облегчён: {before_files} файлов / {before_bytes / 1048576:.1f} МБ -> "
            f"{after_files} файлов / {after_bytes / 1048576:.1f} МБ"
        )
    return stats


def _run_checked(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=runtime.clean_subprocess_env(),
        cwd=str(REPO_ROOT),
        **runtime.subprocess_hidden_kwargs(),
    )


def verify_bundle(
    root: Path | str,
    *,
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
    allow_render: bool = True,
    log: Any = None,
) -> dict[str, Any]:
    """Проверяет структуру и (при возможности) реальный рендер после чистки."""
    root_path = Path(root)
    manifest_path = root_path / MANIFEST_NAME
    if not manifest_path.is_file():
        raise RuntimeError(f"В бандле нет манифеста: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Повреждённый манифест бандла: {exc}") from exc
    node_exe = root_path / "node" / "node.exe"
    cli = hf._resolve_cli_entry(root_path)
    if not node_exe.is_file():
        raise RuntimeError("В бандле отсутствует node/node.exe")
    if cli is None:
        raise RuntimeError("В бандле отсутствует CLI HyperFrames")
    gsap = hf.find_gsap_bundle(root_path)
    if gsap is None:
        raise RuntimeError("В бандле отсутствует локальный GSAP (vendor/npm/gsap@*/dist/gsap.min.js)")
    pkg_json = root_path / "runtime" / "node_modules" / hf.HYPERFRAMES_PACKAGE / "package.json"
    try:
        pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Не читается package.json HyperFrames: {exc}") from exc
    version = str(pkg.get("version") or "")
    if version != hf.HYPERFRAMES_VERSION:
        raise RuntimeError(
            f"Ожидалась версия HyperFrames {hf.HYPERFRAMES_VERSION}, найдена {version!r}"
        )
    node_proc = _run_checked([str(node_exe), "--version"], timeout=10.0)
    node_version = (node_proc.stdout or "").strip().lstrip("vV")
    if node_proc.returncode != 0 or not hf._node_supported(node_version):
        raise RuntimeError(
            f"node.exe не запускается или версия < {hf.NODE_MIN_VERSION}: "
            f"code={node_proc.returncode} version={node_version!r} err={(node_proc.stderr or '')[-300:]}"
        )
    cli_proc = _run_checked([str(node_exe), str(cli), "--version"], timeout=30.0)
    cli_version = (cli_proc.stdout or cli_proc.stderr or "").strip().splitlines()
    if cli_proc.returncode != 0 or not any(hf.HYPERFRAMES_VERSION in line for line in cli_version):
        raise RuntimeError(
            f"CLI HyperFrames не работает после чистки: code={cli_proc.returncode} "
            f"out={(cli_proc.stdout or '')[-200:]!r} err={(cli_proc.stderr or '')[-300:]!r}"
        )

    result: dict[str, Any] = {
        "ok": True,
        "root": str(root_path),
        "manifest": manifest,
        "node_version": node_version,
        "hyperframes_version": version,
        "cli_path": str(cli),
        "gsap_path": str(gsap),
        "smoke_render": "skipped",
    }

    if allow_render:
        ff = Path(ffmpeg) if ffmpeg else None
        fp = Path(ffprobe) if ffprobe else None
        if ff is None or not ff.is_file():
            repo_ff = REPO_ROOT / "tools" / "ffmpeg.exe"
            if repo_ff.is_file():
                ff = repo_ff
        if fp is None and ff is not None:
            sib = ff.with_name("ffprobe.exe" if ff.suffix.lower() == ".exe" else "ffprobe")
            if sib.is_file():
                fp = sib
        browser = hf.resolve_browser(root_path)
        if ff is None or not ff.is_file():
            if log:
                log("Проверка рендера пропущена: FFmpeg не найден")
        elif browser is None:
            if log:
                log("Проверка рендера пропущена: не найден Edge/Chrome")
        else:
            from core import hyperframes_renderer

            with tempfile.TemporaryDirectory(prefix="hf_bundle_verify_") as td:
                try:
                    res = hyperframes_renderer.render_overlay(
                        out_dir=Path(td) / "overlay",
                        duration=1.0,
                        fps=30,
                        style="pop",
                        words=[
                            {"word": "boCut", "start": 0.05, "end": 0.45},
                            {"word": "готов", "start": 0.5, "end": 0.9},
                        ],
                        hook_text="Проверка",
                        hook_duration=0.7,
                        progress_bar=True,
                        ffmpeg=ff,
                        ffprobe=fp,
                        timeout=120.0,
                        root=root_path,
                        log=(lambda m: log(m) if log else None),
                    )
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"Проверочный hyperframes render упал: {exc}") from exc
            if not res.get("ok"):
                raise RuntimeError(
                    f"Проверочный hyperframes render не удался: {res.get('error') or res.get('reason')}"
                )
            result["smoke_render"] = "ok"
            result["smoke_bytes"] = int(res.get("bytes") or 0)
            result["smoke_render_sec"] = float(res.get("hf_render_sec") or 0.0)
            if log:
                log(
                    f"Проверочный рендер после чистки OK: {result['smoke_bytes']} байт, "
                    f"{result['smoke_render_sec']:.2f} с"
                )
    return result


def prepare_bundle(
    output: Path | str,
    *,
    verify: bool = False,
    allow_render: bool = True,
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
    cancel_event: Any = None,
    log: Any = None,
) -> dict[str, Any]:
    """Скачивает Node + HyperFrames, чистит и атомарно устанавливает бандл."""
    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".hf_bundle_tmp_", dir=str(out_path.parent)))
    log_fn = log or (lambda _msg: None)
    try:
        # Переиспользуем проверенную установку менеджера во временный staging.
        hf._install_node(staging, cancel_event=cancel_event, emit=lambda p, s: None, log_fn=log_fn)
        hf._install_hyperframes_runtime(
            staging, cancel_event=cancel_event, emit=lambda p, s: None, log_fn=log_fn
        )
        prune_stats = prune_bundle(staging, log=log_fn)
        manifest = {
            "schema_version": 1,
            "bundled": True,
            "pruned": True,
            "node_version": hf.NODE_VERSION,
            "hyperframes_package": hf.HYPERFRAMES_PACKAGE,
            "hyperframes_version": hf._hyperframes_version(staging) or hf.HYPERFRAMES_VERSION,
            "browser_fallback": "",
            "installed_at": round(time.time(), 3),
            "prune_stats": prune_stats,
        }
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not hf.is_installed(staging):
            raise RuntimeError("После чистки рантайм HyperFrames не прошёл проверку готовности")
        hf._swap_into_place(staging, out_path)
        staging = None
        after_files, after_bytes = _dir_size(out_path)
        result: dict[str, Any] = {
            "ok": True,
            "output": str(out_path),
            "files": after_files,
            "bytes": after_bytes,
            "size_mb": round(after_bytes / 1048576, 2),
            "prune": prune_stats,
            "manifest": manifest,
        }
        if verify:
            verified = verify_bundle(
                out_path,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                allow_render=allow_render,
                log=log_fn,
            )
            result["verify"] = verified
        return result
    finally:
        if staging is not None and Path(staging).exists():
            shutil.rmtree(staging, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подготовка встроенного бандла HyperFrames")
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "build_hyperframes" / "tools" / "hyperframes"),
        help="Каталог для готового бандла (node/, runtime/, .bocut_hyperframes.json)",
    )
    parser.add_argument("--verify", action="store_true", help="Проверить бандл после упаковки")
    parser.add_argument(
        "--skip-render-smoke",
        action="store_true",
        help="При --verify не запускать реальный пробный рендер (только структура/CLI)",
    )
    parser.add_argument("--ffmpeg", default="", help="Путь к ffmpeg.exe для пробного рендера")
    parser.add_argument("--ffprobe", default="", help="Путь к ffprobe.exe для пробного рендера")
    args = parser.parse_args(argv)
    ffmpeg = Path(args.ffmpeg) if args.ffmpeg else None
    if ffmpeg is None:
        for cand in (REPO_ROOT / "packaging" / "bin" / "ffmpeg.exe", REPO_ROOT / "tools" / "ffmpeg.exe"):
            if cand.is_file():
                ffmpeg = cand
                break
    ffprobe = Path(args.ffprobe) if args.ffprobe else None
    if ffprobe is None and ffmpeg is not None:
        sib = ffmpeg.with_name("ffprobe.exe")
        if sib.is_file():
            ffprobe = sib
    result = prepare_bundle(
        args.output,
        verify=args.verify,
        allow_render=not args.skip_render_smoke,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        log=print,
    )
    print(
        json.dumps(
            {
                "ok": result["ok"],
                "output": result["output"],
                "files": result["files"],
                "size_mb": result["size_mb"],
                "verify": result.get("verify", {}).get("smoke_render"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
