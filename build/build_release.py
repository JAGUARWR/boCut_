"""Закрытая Windows-сборка boCut.exe: чистая Nuitka --standalone + Inno Setup.

Исходники компилируются в нативный код (без .py/.pyc в desktop.dist). Все кэши,
временные файлы и артефакты строго на диске сборки (каталог выбирается в
build.build_common.resolve_build_root: STORAGE_ROOT\release_build или D:\boCut_build).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from build import qa_gate  # noqa: E402
from build.build_common import configure_build_env  # noqa: E402
from build.prepare_vendor import prepare_vendor  # noqa: E402
from core import runtime  # noqa: E402

# Пакеты проекта, которые обязательно компилируются в закрытый бинарник.
LOCAL_PACKAGES: tuple[str, ...] = ("core", "studio", "bot", "utils")
FORBIDDEN_INTERNAL_NAMES: tuple[str, ...] = ("core", "studio", "bot", "utils", "ui", "tests", "build")

# Нативные/данные пакеты, которые Nuitka должна включить целиком (DLL + данные).
# Принудительно включаем только пакеты проекта и библиотеки с динамическими
# импортами/нативными данными. Остальные (aiohttp, httpx, fastapi, pydantic,
# openai, numpy, PIL, av, onnxruntime…) Nuitka проследует по импортам сама —
# полный --include-package тянет их тестовые деревья и раздувает анализ/память.
INCLUDE_PACKAGES: tuple[str, ...] = (
    "core", "studio", "bot", "utils",
    "faster_whisper", "ctranslate2", "tokenizers", "huggingface_hub",
    "pythonnet", "clr_loader", "certifi", "tzdata",
    "uvicorn", "aiogram", "cv2",
)
# webview НЕ включаем принудительно: плагин Nuitka pywebview сам выбирает
# платформы (иначе конфликт по webview.platforms.android). Данные — ниже.
INCLUDE_PACKAGE_DATA: tuple[str, ...] = (
    "cv2", "webview", "av", "ctranslate2", "onnxruntime", "numpy", "PIL", "certifi", "tzdata",
)
# unittest НЕ исключаем: aiogram в рантайме импортирует unittest.mock.sentinel
# (aiogram/types/base.py), без него падает режим --run-bot. Остальное — балласт.
NOFOLLOW_IMPORTS: tuple[str, ...] = (
    "pytest", "tkinter", "matplotlib", "scipy", "IPython", "tests", "build",
    "*.tests", "*.test_utils", "*.conftest",
)
FORBIDDEN_DIST_NAMES = {
    ".env", "config.local.json", "bot_last_settings.json",
    "presets_webcams.json", "midroll2.mp4",
}


def _build_frontend() -> Path:
    web_dir = REPO_ROOT / "studio" / "web"
    dist_dir = web_dir / "dist"
    npm_exe = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm_exe:
        raise RuntimeError("Не найден npm в PATH для сборки studio/web")
    print("[release] Сборка фронтенда studio/web (npm run build)…")
    proc = subprocess.run([npm_exe, "run", "build"], cwd=str(web_dir))
    if proc.returncode != 0:
        raise RuntimeError("Ошибка сборки фронтенда studio/web")
    maps = list(dist_dir.rglob("*.map"))
    if maps:
        raise RuntimeError(f"В studio/web/dist найдены source maps (.map): {maps}")
    if not (dist_dir / "index.html").is_file():
        raise RuntimeError(f"Не найден {dist_dir / 'index.html'} после сборки")
    print(f"[release] Фронтенд готов, source maps отсутствуют: {dist_dir}")
    return dist_dir


def compile_nuitka_standalone(build_root: Path) -> Path:
    """Чистая Nuitka --standalone: studio/desktop.py -> desktop.dist/boCut.exe."""
    out_root = build_root / "dist"
    out_root.mkdir(parents=True, exist_ok=True)
    dist_bundle = out_root / "desktop.dist"
    # Очищаем только прошлый dist; кэш desktop.build сохраняем для ускорения.
    shutil.rmtree(dist_bundle, ignore_errors=True)

    cmd: list[str] = [
        sys.executable, "-m", "nuitka",
        "--standalone",
        "--assume-yes-for-downloads",
        "--lto=no",
        "--jobs=4",
        "--no-pyi-file",
        "--windows-console-mode=disable",
        f"--windows-icon-from-ico={REPO_ROOT / 'assets' / 'icon.ico'}",
        f"--output-dir={out_root}",
    ]
    for pkg in INCLUDE_PACKAGES:
        try:
            if importlib.util.find_spec(pkg) is not None:
                cmd.append(f"--include-package={pkg}")
        except (ImportError, ValueError):
            continue
    for pkg in INCLUDE_PACKAGE_DATA:
        try:
            if importlib.util.find_spec(pkg) is not None:
                cmd.append(f"--include-package-data={pkg}")
        except (ImportError, ValueError):
            continue
    for mod in NOFOLLOW_IMPORTS:
        cmd.append(f"--nofollow-import-to={mod}")
    # Явные данные cv2 (haarcascade XML) — гарантия попадания в desktop.dist.
    cmd.append("--include-package-data=cv2")
    cmd.append(str(REPO_ROOT / "studio" / "desktop.py"))

    print("[nuitka] Компиляция boCut.exe (--standalone, --lto=no, кэш desktop.build сохранён)…")
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"Nuitka --standalone завершилась с кодом {proc.returncode}")

    if not dist_bundle.is_dir():
        raise RuntimeError(f"Ожидаемая папка сборки не найдена: {dist_bundle}")
    built_exe = dist_bundle / "desktop.exe"
    target_exe = dist_bundle / "boCut.exe"
    if built_exe.is_file():
        shutil.move(str(built_exe), str(target_exe))
    if not target_exe.is_file():
        raise RuntimeError(f"Ожидаемый бинарник не найден: {target_exe}")
    print(f"[nuitka] Готово за {time.monotonic() - t0:.1f}с -> {target_exe}")
    return dist_bundle


def _copy_vendor_bins(dist_bundle: Path, vendor_bin: Path) -> None:
    target_bin = dist_bundle / "bin"
    target_bin.mkdir(parents=True, exist_ok=True)
    for item in vendor_bin.iterdir():
        if item.is_file():
            shutil.copy2(item, target_bin / item.name)
    print(f"[release] Vendor-бинарники -> {target_bin}")


def _copy_clean_assets(dist_bundle: Path, web_dist: Path) -> None:
    """Копирует только чистые ассеты (без личных баннеров/настроек)."""
    target_web = dist_bundle / "studio" / "web" / "dist"
    target_web.mkdir(parents=True, exist_ok=True)
    for item in web_dist.iterdir():
        dest = target_web / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)

    assets_map = {
        REPO_ROOT / "assets" / "icon.ico": dist_bundle / "assets" / "icon.ico",
        REPO_ROOT / "assets" / "banners" / "demo_banner.png": dist_bundle / "assets" / "banners" / "demo_banner.png",
        REPO_ROOT / "assets" / "models" / "yunet.onnx": dist_bundle / "assets" / "models" / "yunet.onnx",
        REPO_ROOT / "assets" / "fonts" / "Montserrat-ExtraBold.ttf": dist_bundle / "assets" / "fonts" / "Montserrat-ExtraBold.ttf",
    }
    for src, dst in assets_map.items():
        if not src.is_file():
            raise RuntimeError(f"Обязательный ассет не найден: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # Локальная копия haar-каскада как fallback для отказоустойчивого детектора лиц.
    try:
        import cv2

        haar_src = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if haar_src.is_file():
            haar_dst = dist_bundle / "assets" / "models" / "haarcascade_frontalface_default.xml"
            shutil.copy2(haar_src, haar_dst)
    except Exception:
        pass
    print(f"[release] Чистые ассеты и frontend скопированы в {dist_bundle}")


def audit_dist_bundle(dist_bundle: Path) -> None:
    """Строгий аудит закрытой Nuitka-сборки: нет .py/.pyc/.map/секретов/личных баннеров."""
    required = [
        dist_bundle / "boCut.exe",
        dist_bundle / "bin" / "ffmpeg.exe",
        dist_bundle / "bin" / "ffprobe.exe",
        dist_bundle / "bin" / "yt-dlp.exe",
        dist_bundle / "bin" / "deno.exe",
        dist_bundle / "studio" / "web" / "dist" / "index.html",
        dist_bundle / "assets" / "icon.ico",
        dist_bundle / "assets" / "banners" / "demo_banner.png",
        dist_bundle / "assets" / "models" / "yunet.onnx",
        dist_bundle / "assets" / "fonts" / "Montserrat-ExtraBold.ttf",
    ]
    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError(f"В сборке отсутствуют обязательные файлы: {missing}")

    leaked_source: list[str] = []
    leaked_secrets: list[str] = []
    for p in dist_bundle.rglob("*"):
        if not p.is_file():
            continue
        suffix = p.suffix.lower()
        if suffix in (".py", ".pyc", ".pyi", ".map"):
            leaked_source.append(str(p.relative_to(dist_bundle)))
        if p.name.lower() in FORBIDDEN_DIST_NAMES:
            leaked_secrets.append(str(p.relative_to(dist_bundle)))
    if leaked_source:
        raise RuntimeError(f"Исходные .py/.pyc/.map в закрытой сборке: {leaked_source[:15]}")
    if leaked_secrets:
        raise RuntimeError(f"Секреты/личные файлы в сборке: {leaked_secrets[:15]}")

    banners_dir = dist_bundle / "assets" / "banners"
    personal = [p.name for p in banners_dir.iterdir()
                if p.is_file() and p.suffix.lower() in (".mp4", ".gif", ".mov", ".webm")]
    if personal:
        raise RuntimeError(f"Личные видеобаннеры в сборке: {personal}")
    print(f"[audit] Закрытый Nuitka-бандл чист (0 .py/.pyc/.map/секретов): {dist_bundle}")


def find_iscc() -> Path:
    for cand in (
        shutil.which("iscc"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
        str(Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe"),
    ):
        if cand and Path(cand).is_file():
            return Path(cand)
    raise FileNotFoundError("Не найден ISCC.exe (Inno Setup 6)")


def _numeric_version(version: str) -> str:
    """Версия для VersionInfoVersion (Windows требует 4 числовых компонента)."""
    base = str(version or "").split("-", 1)[0]
    if not re.fullmatch(r"\d+\.\d+\.\d+", base):
        raise RuntimeError(f"Версия приложения должна начинаться с x.y.z: {version}")
    return f"{base}.0"


def prepare_hyperframes_bundle(build_root: Path, vendor_bin: Path | None = None) -> Path:
    """Готовит встроенный HyperFrames runtime для Setup.exe (как в CI)."""
    out_dir = build_root / "hyperframes" / "tools" / "hyperframes"
    script = REPO_ROOT / "scripts" / "prepare_hyperframes_bundle.py"
    cmd = [
        sys.executable,
        str(script),
        "--output",
        str(out_dir),
        "--verify",
    ]
    ffmpeg = (vendor_bin / "ffmpeg.exe") if vendor_bin is not None else (REPO_ROOT / "tools" / "ffmpeg.exe")
    ffprobe = ffmpeg.with_name("ffprobe.exe")
    if ffmpeg.is_file():
        cmd += ["--ffmpeg", str(ffmpeg)]
    if ffprobe.is_file():
        cmd += ["--ffprobe", str(ffprobe)]
    print(f"[release] Подготовка встроенного HyperFrames runtime -> {out_dir}…")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"Подготовка HyperFrames bundle завершилась с кодом {proc.returncode}")
    if not (out_dir / ".bocut_hyperframes.json").is_file() or not (out_dir / "node" / "node.exe").is_file():
        raise RuntimeError(f"Неполный HyperFrames bundle: {out_dir}")
    return out_dir


def build_installer(build_root: Path, hyperframes_dir: Path) -> Path:
    from core.runtime import APP_VERSION

    version_numeric = _numeric_version(APP_VERSION)
    iscc = find_iscc()
    # Единый сценарий установщика (аудит M-4): легаси build/boCut.iss удалён.
    # Nuitka-вывод передаём через define'ы, поведение CI (PyInstaller) не меняется.
    iss = REPO_ROOT / "packaging" / "installer.iss"
    nuitka_dist = build_root / "dist" / "desktop.dist"
    if not nuitka_dist.is_dir():
        raise RuntimeError(f"Не найден каталог сборки Nuitka: {nuitka_dist}")
    if not hyperframes_dir.is_dir():
        raise RuntimeError(f"Не найден подготовленный HyperFrames bundle: {hyperframes_dir}")
    cmd = [
        str(iscc),
        f"/DAppVersion={APP_VERSION}",
        f"/DAppVersionNumeric={version_numeric}",
        f"/DAppSourceDir={nuitka_dist}",
        f"/DAppOutputDir={build_root / 'installer'}",
        f"/DAppOutputName=boCut_Setup_v{APP_VERSION}",
        "/DAppExeName=boCut.exe",
        f"/DHyperframesDir={hyperframes_dir}",
        str(iss),
    ]
    print(f"[installer] Запуск {iscc} (версия v{APP_VERSION})…")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"ISCC.exe завершился с кодом {proc.returncode}")

    installer_exe = build_root / "installer" / f"boCut_Setup_v{APP_VERSION}.exe"
    if not installer_exe.is_file():
        raise RuntimeError(f"Установщик не создан: {installer_exe}")

    h = hashlib.sha256()
    with installer_exe.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    sha_file = build_root / "installer" / "SHA256SUMS.txt"
    sha_file.write_text(f"{h.hexdigest()}  {installer_exe.name}\n", encoding="utf-8")
    print(f"[installer] Готово: {installer_exe} ({installer_exe.stat().st_size / (1024 * 1024):.1f} МБ)")
    print(f"[installer] SHA256: {h.hexdigest()}")
    return installer_exe


def _wait_project_ready(base_url: str, token: str, pid: str, timeout: float, label: str) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        req = urllib.request.Request(f"{base_url}/api/projects/{pid}", headers={"X-API-Token": token})
        with urllib.request.urlopen(req, timeout=25.0) as r:
            detail = json.loads(r.read().decode("utf-8"))
        st = detail["project"]["status"]
        if st == "ready":
            return detail
        if st in ("error", "failed", "cancelled"):
            raise RuntimeError(f"{label}: статус {st}: {detail['project'].get('error_text')}")
        time.sleep(0.5)
    raise RuntimeError(f"{label}: не завершился за {timeout:.0f} с")


def _create_project(base_url: str, token: str, source: str, title: str, config: dict) -> str:
    payload = json.dumps({"source": source, "title": title, "config": config}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/projects", data=payload,
        headers={"Content-Type": "application/json", "X-API-Token": token}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=15.0) as r:
        return json.loads(r.read().decode("utf-8"))["project"]["id"]


def smoke_test_frozen_exe(dist_bundle: Path, build_root: Path) -> dict:
    """Расширенный живой E2E smoke скомпилированного boCut.exe (изоляция на E:)."""
    from core.runtime import APP_VERSION

    smoke_root = build_root / "smoke_appdata"
    smoke_storage = build_root / "smoke_storage"
    smoke_output = build_root / "smoke_output"
    for d in (smoke_root, smoke_storage, smoke_output):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)

    ffmpeg_exe = dist_bundle / "bin" / "ffmpeg.exe"
    test_mp4 = smoke_storage / "smoke_input_6s.mp4"
    gen = subprocess.run(
        [
            str(ffmpeg_exe), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=6",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=6",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", str(test_mp4),
        ],
        capture_output=True, text=True, timeout=45,
        **runtime.subprocess_hidden_kwargs(),
    )
    if gen.returncode != 0 or not test_mp4.is_file():
        raise RuntimeError(f"Smoke: не удалось создать тестовый mp4: {gen.stderr}")

    exe = dist_bundle / "boCut.exe"
    smoke_token = secrets.token_urlsafe(32)
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(smoke_root)
    env["STORAGE_ROOT"] = str(smoke_storage)
    env["OUTPUT_DIR"] = str(smoke_output)
    env["ONBOARDING_DONE"] = "1"
    env["STUDIO_PORT"] = "18777"
    env["BOCUT_API_TOKEN"] = smoke_token
    base_url = "http://127.0.0.1:18777"

    # 1) Нативный self-test-runtime внутри самого boCut.exe.
    selftest_path = build_root / "smoke_selftest_runtime.json"
    selftest_path.unlink(missing_ok=True)
    st = subprocess.run(
        [str(exe), "--self-test-runtime", "--result-file", str(selftest_path)],
        env=env, cwd=str(dist_bundle), capture_output=True, text=True, timeout=180,
        **runtime.subprocess_hidden_kwargs(),
    )
    if not selftest_path.is_file():
        raise RuntimeError(f"--self-test-runtime не создал отчёт (код {st.returncode}): {(st.stderr or '')[-300:]}")
    st_data = json.loads(selftest_path.read_text(encoding="utf-8"))
    if st.returncode != 0 or not st_data.get("ok"):
        raise RuntimeError(f"--self-test-runtime провален: {json.dumps(st_data, ensure_ascii=False)}")
    print(f"[smoke] --self-test-runtime OK (OpenCV {st_data.get('cv2_version')}): {json.dumps(st_data.get('checks', {}), ensure_ascii=False)}")

    print("[smoke] Запуск boCut.exe в изолированном профиле…")
    proc = subprocess.Popen(
        [str(exe)], env=env, cwd=str(dist_bundle),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        **runtime.subprocess_hidden_kwargs(),
    )
    try:
        deadline = time.monotonic() + 40.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                raise RuntimeError(f"boCut.exe завершился с кодом {proc.returncode}\n{out}\n{err}")
            try:
                ping = urllib.request.Request(f"{base_url}/api/ping", headers={"X-API-Token": smoke_token})
                with urllib.request.urlopen(ping, timeout=2.0) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.25)
        if not ready:
            raise RuntimeError("boCut.exe не поднял /api/ping за 40 секунд")

        # 2) Безопасность: без токена строго 401; CORS без wildcard.
        for ep in ("/api/health", "/api/settings"):
            code = 0
            try:
                urllib.request.urlopen(f"{base_url}{ep}", timeout=5.0)
            except urllib.error.HTTPError as err:
                code = err.code
            assert code == 401, f"Ожидался 401 без токена на {ep}, получено {code}"
        evil = urllib.request.Request(
            f"{base_url}/api/health",
            headers={"X-API-Token": smoke_token, "Origin": "https://evil.example"},
        )
        with urllib.request.urlopen(evil, timeout=25.0) as r:
            acao = r.headers.get("Access-Control-Allow-Origin")
            assert acao != "*" and acao != "https://evil.example", f"Опасный CORS ACAO: {acao}"
        print("[smoke] Безопасность OK: 401 без токена, CORS без wildcard")

        def _get_json(path: str) -> dict:
            req = urllib.request.Request(f"{base_url}{path}", headers={"X-API-Token": smoke_token})
            with urllib.request.urlopen(req, timeout=25.0) as r:
                return json.loads(r.read().decode("utf-8"))

        health = _get_json("/api/health")
        assert health.get("app_version") == APP_VERSION, health
        assert health.get("frozen") is True, health
        assert health.get("ffmpeg_ok") is True, health

        sess = urllib.request.Request(
            f"{base_url}/api/auth/session", data=b"",
            headers={"X-API-Token": smoke_token}, method="POST",
        )
        with urllib.request.urlopen(sess, timeout=5.0) as r:
            set_cookie = r.headers.get("Set-Cookie") or ""
            assert "bocut_session=" in set_cookie and "httponly" in set_cookie.lower(), set_cookie
            cookie_pair = set_cookie.split(";", 1)[0]

        prev = urllib.request.Request(
            f"{base_url}/api/retention/preview/ring_escape?size=hd", headers={"Cookie": cookie_pair},
        )
        with urllib.request.urlopen(prev, timeout=15.0) as r:
            png = r.read()
            assert png[:8] == b"\x89PNG\r\n\x1a\n"
            pw, _ = struct.unpack(">II", png[16:24])
            assert pw >= 480, f"Мыльное превью залипалки: width={pw}"

        # 3) Два реальных E2E-рендера через HTTP API живого boCut.exe.
        pid_crop = _create_project(base_url, smoke_token, str(test_mp4), "Smoke Crop", {
            "mode": "duration", "clip_len": 4.0, "crop_mode": "auto", "sub_style": "Выкл",
        })
        crop_detail = _wait_project_ready(base_url, smoke_token, pid_crop, 120.0, "Smoke Кроп")
        crop_clips = [c for c in crop_detail["clips"] if c.get("status") == "ready" and c.get("mp4_path")]
        assert crop_clips, f"Кроп: нет готовых клипов: {crop_detail}"
        crop_mp4 = Path(crop_clips[0]["mp4_path"])
        assert crop_mp4.is_file() and crop_mp4.stat().st_size > 51_200, f"Кроп: малый mp4: {crop_mp4}"
        print(f"[smoke] E2E Кроп (cv2 детектор лиц) OK: {crop_mp4.name} {crop_mp4.stat().st_size // 1024} КБ")

        pid_split = _create_project(base_url, smoke_token, str(test_mp4), "Smoke Split", {
            "mode": "duration", "clip_len": 4.0, "crop_mode": "split",
            "webcam_locked": True, "webcam_region": [0.69, 0.66, 0.30, 0.33],
            "retention_preset": "ring_escape", "sub_style": "Выкл",
        })
        split_detail = _wait_project_ready(base_url, smoke_token, pid_split, 180.0, "Smoke Сплит+залипалка")
        split_clips = [c for c in split_detail["clips"] if c.get("status") == "ready" and c.get("mp4_path")]
        assert split_clips, f"Сплит: нет готовых клипов: {split_detail}"
        split_mp4 = Path(split_clips[0]["mp4_path"])
        assert split_mp4.is_file() and split_mp4.stat().st_size > 51_200, f"Сплит: малый mp4: {split_mp4}"
        print(f"[smoke] E2E Сплит + ring_escape OK: {split_mp4.name} {split_mp4.stat().st_size // 1024} КБ")

        crash_logs = list(smoke_root.rglob("crash.log"))
        assert not crash_logs, f"crash.log в профиле smoke: {crash_logs}"
        print("[smoke] Расширенный live smoke boCut.exe пройден полностью")
        return st_data
    finally:
        if proc.poll() is None:
            runtime.kill_process_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def main() -> None:
    t_total = time.monotonic()
    timings: dict[str, float] = {}
    # Кэши и TEMP/TMP уводим на диск сборки ДО qa_gate.
    build_root = configure_build_env()

    t0 = time.monotonic()
    qa_gate.run_all()
    timings["qa_gate"] = time.monotonic() - t0

    t0 = time.monotonic()
    web_dist = _build_frontend()
    vendor_bin = prepare_vendor(build_root)
    timings["frontend_vendor"] = time.monotonic() - t0

    t0 = time.monotonic()
    dist_bundle = compile_nuitka_standalone(build_root)
    timings["nuitka"] = time.monotonic() - t0

    _copy_vendor_bins(dist_bundle, vendor_bin)
    _copy_clean_assets(dist_bundle, web_dist)
    audit_dist_bundle(dist_bundle)

    t0 = time.monotonic()
    hyperframes_dir = prepare_hyperframes_bundle(build_root, vendor_bin)
    timings["hyperframes"] = time.monotonic() - t0

    t0 = time.monotonic()
    selftest = smoke_test_frozen_exe(dist_bundle, build_root)
    timings["smoke"] = time.monotonic() - t0

    t0 = time.monotonic()
    installer = build_installer(build_root, hyperframes_dir)
    timings["installer"] = time.monotonic() - t0

    print("\n=== Отчёт о сборке boCut v" + runtime.APP_VERSION + " ===")
    for stage, secs in timings.items():
        print(f"  {stage:16s}: {secs:7.1f} с")
    print(f"  {'ИТОГО':16s}: {time.monotonic() - t_total:7.1f} с")
    print(f"  cv2 self-test: {json.dumps(selftest.get('checks', {}), ensure_ascii=False)}")
    print(f"  Установщик: {installer} ({installer.stat().st_size / (1024 * 1024):.1f} МБ)")
    sha = (build_root / "installer" / "SHA256SUMS.txt").read_text(encoding="utf-8").strip()
    print(f"  SHA256SUMS: {sha}")


if __name__ == "__main__":
    main()
