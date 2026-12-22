import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from core import runtime
from studio.server.app import create_app
from studio.server.db import StudioDB
from utils.system_check import SystemInfo


class TestBannerPreviewEndpoints(unittest.TestCase):
    _HAS_FFMPEG = runtime.find_ffmpeg() is not None
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.banners_dir = self.root / "banners"
        self.banners_dir.mkdir(parents=True, exist_ok=True)

        # Синтетический зелёный баннер 64x64 с красным прямоугольником в центре
        im = Image.new("RGB", (64, 64), (0, 177, 64))
        for y in range(20, 44):
            for x in range(20, 44):
                im.putpixel((x, y), (220, 40, 40))
        im.save(self.banners_dir / "green_test.png", format="PNG")

        self.db = StudioDB(self.root / "studio.db")
        self.token = "test-banner-token-123"
        ff = runtime.find_ffmpeg() or "ffmpeg"
        fp = runtime.find_ffprobe() or "ffprobe"
        self.sysinfo = SystemInfo(ffmpeg=ff, ffprobe=fp, nvenc=False)

        self._patches = [
            mock.patch("core.paths.banner_search_dirs", return_value=[self.banners_dir]),
            mock.patch("core.paths.primary_banners_dir", return_value=self.banners_dir),
            mock.patch("studio.server.app.check_system", return_value=self.sysinfo),
        ]
        for p in self._patches:
            p.start()

        self.app = create_app(db=self.db, api_token=self.token)
        self.client = TestClient(self.app)

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_auth_and_path_traversal_protection(self):
        r_unauth = self.client.get("/api/banners/green_test.png/preview")
        self.assertEqual(r_unauth.status_code, 401)

        r_media_unauth = self.client.get("/api/banners/green_test.png/media")
        self.assertEqual(r_media_unauth.status_code, 401)

        headers = {"X-API-Token": self.token}
        for bad_name in ("..%2F.env", "..%5C.env", "sub%2Ffile.png"):
            r1 = self.client.get(f"/api/banners/{bad_name}/preview", headers=headers)
            self.assertIn(r1.status_code, (400, 404), f"bad_name={bad_name} -> {r1.status_code}")
            r2 = self.client.get(f"/api/banners/{bad_name}/media", headers=headers)
            self.assertIn(r2.status_code, (400, 404), f"bad_name={bad_name} -> {r2.status_code}")

    @unittest.skipUnless(_HAS_FFMPEG, "нужен ffmpeg (на чистом раннере ставится prepare_vendor)")
    def test_list_banners_metadata_media_and_green_key_preview_png(self):
        headers = {"X-API-Token": self.token}
        r_list = self.client.get("/api/banners", headers=headers)
        self.assertEqual(r_list.status_code, 200)
        banners = r_list.json()["banners"]
        self.assertEqual(len(banners), 1)
        self.assertEqual(banners[0]["width"], 64)
        self.assertEqual(banners[0]["height"], 64)
        self.assertFalse(banners[0]["is_video"])

        r_media = self.client.get("/api/banners/green_test.png/media", headers=headers)
        self.assertEqual(r_media.status_code, 200)
        self.assertTrue(r_media.headers.get("content-type", "").startswith("image/"))

        r_prev = self.client.get(
            "/api/banners/green_test.png/preview?bg_mode=green&similarity=0.22&blend=0.08",
            headers=headers,
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.headers.get("content-type"), "image/png")
        out_img = Image.open(io.BytesIO(r_prev.content))
        self.assertEqual(out_img.mode, "RGBA")
        # Углы (зелёный фон) должны стать прозрачными, а красный центр остаться непрозрачным
        self.assertEqual(out_img.getpixel((2, 2))[3], 0)
        self.assertEqual(out_img.getpixel((32, 32))[3], 255)

        manual = self.client.get(
            "/api/banners/green_test.png/preview?bg_mode=green&key_color=DC2828",
            headers=headers,
        )
        self.assertEqual(manual.status_code, 200)
        png = Image.open(io.BytesIO(manual.content))
        self.assertEqual(png.getpixel((2, 2))[3], 255)
        self.assertEqual(png.getpixel((32, 32))[3], 0)


if __name__ == "__main__":
    unittest.main()
