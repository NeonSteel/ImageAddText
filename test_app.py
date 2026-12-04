import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="addtext-test-"))
os.environ["ADDTEXT_DATA"] = str(ROOT)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image, ImageDraw

import app as application
from app import TTL_SECONDS, app, cleanup_expired


def jpeg_bytes(image, **options):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", **options)
    return buffer.getvalue()


def solid(width, height, color):
    return Image.new("RGB", (width, height), color)


class AddTextTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True})

    def upload(self, pairs):
        return self.client.post(
            "/api/upload",
            data={"files": pairs},
            content_type="multipart/form-data",
        )

    def test_rejects_non_image_and_keeps_a_real_photo(self):
        photo = jpeg_bytes(solid(640, 480, "#67a0c8"), quality=90)
        response = self.upload(
            [
                (io.BytesIO(b"hello"), "메모.txt"),
                (io.BytesIO(photo), "바다.jpg"),
            ]
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("이미지", body)
        self.assertNotIn("\\u", body)
        data = response.get_json()
        self.assertEqual(len(data["errors"]), 1)
        self.assertEqual(len(data["images"]), 1)
        self.assertEqual(data["images"][0]["width"], 640)
        self.assertEqual(data["images"][0]["filename"], "바다.jpg")

    def test_phone_orientation_and_large_photo(self):
        portrait = Image.new("RGB", (240, 120), "#2458d6")
        draw = ImageDraw.Draw(portrait)
        draw.rectangle((0, 0, 50, 120), fill="#e23b2f")
        exif = portrait.getexif()
        exif[274] = 6
        turned = jpeg_bytes(portrait, quality=95, exif=exif)

        heavy = Image.frombytes("RGB", (3000, 2200), os.urandom(3000 * 2200 * 3))
        heavy_bytes = jpeg_bytes(heavy, quality=95)
        heavy.close()
        self.assertGreater(len(heavy_bytes), 5 * 1024 * 1024, len(heavy_bytes))

        response = self.upload(
            [
                (io.BytesIO(turned), "세로.jpg"),
                (io.BytesIO(heavy_bytes), "큰사진.jpg"),
            ]
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        images = {item["filename"]: item for item in response.get_json()["images"]}
        self.assertEqual((images["세로.jpg"]["width"], images["세로.jpg"]["height"]), (120, 240))
        self.assertGreater(images["큰사진.jpg"]["bytes"], 5 * 1024 * 1024)

        preview = self.client.get(images["세로.jpg"]["previewUrl"])
        self.assertEqual(preview.status_code, 200)
        oriented = Image.open(io.BytesIO(preview.data))
        self.assertEqual(oriented.size, (120, 240))
        red = oriented.getpixel((60, 8))
        blue = oriented.getpixel((60, 80))
        self.assertGreater(red[0], 180)
        self.assertGreater(blue[2], blue[0])

        outsider = app.test_client()
        self.assertEqual(outsider.get(images["세로.jpg"]["previewUrl"]).status_code, 404)

    def test_separate_downloads_keep_both_files_when_names_match(self):
        photo = jpeg_bytes(solid(320, 200, "#224466"), quality=90)
        response = self.upload(
            [
                (io.BytesIO(photo), "같은.jpg"),
                (io.BytesIO(photo), "같은.jpg"),
            ]
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        saved = self.client.post("/api/download", json={"mode": "files", "overlays": {}})
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        files = saved.get_json()["files"]
        self.assertEqual([item["filename"] for item in files], ["같은.jpg", "같은_2.jpg"])
        for item in files:
            downloaded = self.client.get(item["url"])
            self.assertEqual(downloaded.status_code, 200)
            self.assertTrue(downloaded.data.startswith(b"\xff\xd8"))

    def test_text_render_zip_and_expiry(self):
        sky = jpeg_bytes(solid(1400, 900, "#3a6ea5"), quality=95)
        sand = jpeg_bytes(solid(800, 600, "#d8a15a"), quality=90)
        response = self.upload(
            [
                (io.BytesIO(sky), "풍경.jpg"),
                (io.BytesIO(sand), "모래.jpg"),
            ]
        )
        images = response.get_json()["images"]
        first, second = images
        layer = {
            "id": "layer000000000001",
            "text": "안녕하세요\n바다",
            "x": 0.5,
            "y": 0.72,
            "fontSizeRatio": 0.08,
            "color": "#ffffff",
            "bold": True,
            "align": "center",
            "strokeColor": "#111111",
            "strokeRatio": 0.08,
            "background": True,
            "backgroundColor": "#111111",
            "backgroundOpacity": 1,
        }
        overlays = {first["id"]: [layer], second["id"]: [{**layer, "text": "두 번째"}]}
        saved = self.client.post(
            "/api/download",
            json={"mode": "zip", "overlays": overlays},
        )
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        payload = saved.get_json()
        self.assertEqual(payload["filename"], "글자넣은_사진.zip")
        archive = self.client.get(payload["url"])
        self.assertEqual(archive.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(archive.data)) as bundle:
            names = bundle.namelist()
            self.assertEqual(sorted(names), ["모래.jpg", "풍경.jpg"])
            rendered = Image.open(io.BytesIO(bundle.read("풍경.jpg")))
        rendered.save(ROOT / "visual.jpg", quality=95)
        bright = 0
        width, height = rendered.size
        for y in range(int(height * 0.55), int(height * 0.9)):
            for x in range(int(width * 0.3), int(width * 0.7)):
                pixel = rendered.getpixel((x, y))
                if min(pixel) > 230:
                    bright += 1
        self.assertGreater(bright, 30, bright)

        state = self.client.get("/api/state").get_json()
        self.assertEqual(len(state["images"]), 2)
        folder = None
        for candidate in application.DATA_ROOT.iterdir():
            manifest_path = candidate / "manifest.json"
            if not manifest_path.is_file():
                continue
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if any(image.get("filename") == "풍경.jpg" for image in data.get("images", [])):
                folder = candidate
                break
        self.assertIsNotNone(folder)
        manifest_path = folder / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expired_original = None
        for image in manifest["images"]:
            if image["filename"] == "풍경.jpg":
                image["createdAt"] -= TTL_SECONDS + 30
                expired_original = image["stored"]
        for item in manifest["outputs"]:
            if item.get("filename") == "풍경.jpg":
                item["createdAt"] -= TTL_SECONDS + 30
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        cleanup_expired()
        left = self.client.get("/api/state").get_json()
        self.assertEqual([item["filename"] for item in left["images"]], ["모래.jpg"])
        self.assertFalse((folder / expired_original).exists())
        self.assertTrue(any(image["filename"] == "모래.jpg" for image in json.loads(manifest_path.read_text(encoding="utf-8"))["images"]))


if __name__ == "__main__":
    unittest.main()
