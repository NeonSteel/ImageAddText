"""사진에 글자를 올려 저장하는 로컬 웹 앱.

올린 원본과 만들어진 이미지는 생긴 뒤 1시간이 지나면 삭제된다.
앱이 꺼져 있던 시간은 다음 실행 때 한 번에 정리한다.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import socket
import threading
import time
import uuid
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file, session
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from zipfile import ZIP_STORED, ZipFile

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIC_OK = True
except Exception:
    HEIC_OK = False

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("addtext")

BASE_DIR = Path(__file__).resolve().parent
FONT_REGULAR = BASE_DIR / "static" / "fonts" / "NanumGothic-Regular.ttf"
FONT_BOLD = BASE_DIR / "static" / "fonts" / "NanumGothic-Bold.ttf"

TTL_SECONDS = 60 * 60
CLEANUP_INTERVAL = 30
MAX_IMAGES = 30
MAX_FILE_BYTES = 80 * 1024 * 1024
MAX_CONTENT_LENGTH = 2 * 1024 * 1024 * 1024
MAX_PIXELS = 140_000_000
MAX_EDGE = 20_000
PREVIEW_EDGE = 1920
MAX_TEXT = 500
MAX_LINES = 12
MAX_LAYERS = 20

Image.MAX_IMAGE_PIXELS = MAX_PIXELS + 1_000_000

ID_RE = re.compile(r"[0-9a-f]{32}")
LAYER_ID_RE = re.compile(r"[A-Za-z0-9]{8,32}")
ALLOWED_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "GIF": ".gif",
    "BMP": ".bmp",
    "HEIF": ".heic",
    "MPO": ".jpg",
}

LOCK = threading.Lock()


def default_data_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "AddText" / "storage"


DATA_ROOT = Path(os.environ.get("ADDTEXT_DATA") or default_data_root())
DATA_ROOT.mkdir(parents=True, exist_ok=True)


def load_secret() -> str:
    path = DATA_ROOT / ".secret"
    if path.is_file():
        key = path.read_text(encoding="utf-8").strip()
        if key:
            return key
    key = uuid.uuid4().hex + uuid.uuid4().hex
    path.write_text(key, encoding="utf-8")
    return key


app = Flask(__name__)
app.config.update(
    SECRET_KEY=load_secret(),
    MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    SEND_FILE_MAX_AGE_DEFAULT=0,
    TEMPLATES_AUTO_RELOAD=True,
)
app.json.ensure_ascii = False
# Cloudflare Tunnel → Nginx Proxy Manager → 이 앱. 바로 앞의 NPM 한 단만 신뢰한다.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)


def clamp_number(value, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return max(low, min(high, number))


def clean_color(value, default: str) -> str:
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.lower()
    return default


def hex_rgb(value: str) -> tuple[int, int, int]:
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def display_name(name: str) -> str:
    base = Path(name or "photo").name
    base = re.sub(r"[\x00-\x1f]+", "", base).strip()
    return base[:120] or "photo"


def file_stem(filename: str) -> str:
    stem = Path(filename or "photo").stem
    stem = re.sub(r'[\\/:*?"<>|]+', "", stem).strip().rstrip(".")
    return stem[:80] or "photo"


def empty_manifest() -> dict:
    return {"createdAt": time.time(), "images": [], "overlays": {}, "outputs": []}


def load_manifest(folder: Path) -> dict:
    path = folder / "manifest.json"
    if not path.is_file():
        return empty_manifest()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_manifest()
    if not isinstance(data, dict):
        return empty_manifest()
    data.setdefault("createdAt", time.time())
    data.setdefault("images", [])
    data.setdefault("overlays", {})
    data.setdefault("outputs", [])
    return data


def save_manifest(folder: Path, data: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "manifest.json"
    temporary = folder / "manifest.json.tmp"
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)


def remove_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("파일을 지우지 못했습니다: %s", path.name)


def safe_join(root: Path, relative: str) -> Path:
    if not relative or ".." in Path(relative).parts:
        raise ValueError("bad path")
    path = (root / relative).resolve()
    root_resolved = root.resolve()
    if path != root_resolved and root_resolved not in path.parents:
        raise ValueError("bad path")
    return path


def rel_path(folder: Path, path: Path) -> str:
    return path.resolve().relative_to(folder.resolve()).as_posix()


def ensure_session() -> str:
    sid = session.get("sid", "")
    if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
        sid = uuid.uuid4().hex
        session["sid"] = sid
    session.permanent = True
    return sid


def session_dir(create: bool = False) -> Path:
    folder = DATA_ROOT / ensure_session()
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


@lru_cache(maxsize=160)
def load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    path = FONT_BOLD if bold else FONT_REGULAR
    if not path.is_file():
        raise RuntimeError(f"폰트 파일이 없습니다: {path}")
    return ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)


def build_font_metrics() -> dict:
    metrics = {}
    for key, bold in (("regular", False), ("bold", True)):
        font = load_font(bold, 1000)
        ascent, descent = font.getmetrics()
        metrics[key] = {
            "lineHeight": round((ascent + descent) / 1000, 4),
            "ascent": round(ascent / 1000, 4),
            "descent": round(descent / 1000, 4),
            "spacingRatio": 0,
        }
    return metrics


FONT_METRICS = build_font_metrics()


def clean_layer_id(value) -> str:
    if isinstance(value, str) and LAYER_ID_RE.fullmatch(value):
        return value
    return uuid.uuid4().hex[:16]


def normalize_text(value) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = text.split("\n")[:MAX_LINES]
    return "\n".join(lines)[:MAX_TEXT]


def normalize_layers(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    layers = []
    seen: set[str] = set()
    for item in raw[:MAX_LAYERS]:
        if not isinstance(item, dict):
            continue
        layer_id = clean_layer_id(item.get("id"))
        while layer_id in seen:
            layer_id = uuid.uuid4().hex[:16]
        seen.add(layer_id)
        align = item.get("align")
        pin_x = item.get("pinX")
        pin_y = item.get("pinY")
        layers.append(
            {
                "id": layer_id,
                "text": normalize_text(item.get("text")),
                "x": round(clamp_number(item.get("x"), 0, 1, 0), 5),
                "y": round(clamp_number(item.get("y"), 0, 1, 0), 5),
                "marginRatio": round(clamp_number(item.get("marginRatio"), 0, 0.2, 0), 5),
                "pinX": pin_x if pin_x in ("left", "center", "right") else None,
                "pinY": pin_y if pin_y in ("top", "center", "bottom") else None,
                "fontSizeRatio": round(clamp_number(item.get("fontSizeRatio"), 0.02, 0.16, 0.055), 5),
                "color": clean_color(item.get("color"), "#000000"),
                "bold": bool(item.get("bold")),
                "align": align if align in ("left", "center", "right") else "left",
                "strokeColor": clean_color(item.get("strokeColor"), "#ffffff"),
                "strokeRatio": round(clamp_number(item.get("strokeRatio"), 0, 0.2, 0), 5),
                "background": True if "background" not in item else bool(item.get("background")),
                "backgroundColor": clean_color(item.get("backgroundColor"), "#ffffff"),
                "backgroundOpacity": background_opacity(item),
                "borderColor": clean_color(item.get("borderColor"), "#111111"),
                "borderRatio": round(clamp_number(item.get("borderRatio"), 0, 0.2, 0), 5),
            }
        )
    return layers


def background_opacity(item: dict) -> float:
    if "backgroundOpacity" in item:
        raw = item.get("backgroundOpacity")
    elif "opacity" in item:
        raw = item.get("opacity")
    else:
        raw = None
    return round(clamp_number(raw, 0, 1, 0.5), 5)


def normalize_overlays(raw, valid_ids: set[str]) -> dict:
    if not isinstance(raw, dict):
        return {}
    return {key: normalize_layers(layers) for key, layers in raw.items() if key in valid_ids}


def open_image(path: Path) -> Image.Image:
    source = Image.open(path)
    transposed = None
    try:
        if getattr(source, "is_animated", False):
            source.seek(0)
        width, height = source.size
        if width < 1 or height < 1 or width * height > MAX_PIXELS or max(width, height) > MAX_EDGE:
            raise ValueError("이미지가 너무 큽니다. 카메라의 최고 해상도 원본 대신 일반 사진으로 올려 주세요.")
        transposed = ImageOps.exif_transpose(source)
        transposed.load()
    except ValueError:
        if transposed is not None and transposed is not source:
            transposed.close()
        source.close()
        raise
    except Exception as error:
        if transposed is not None and transposed is not source:
            transposed.close()
        source.close()
        raise ValueError("이미지 파일을 열 수 없습니다.") from error
    if transposed is not source:
        source.close()
    return transposed


def has_alpha(image: Image.Image) -> bool:
    if image.mode in ("RGBA", "LA"):
        low, _high = image.getchannel("A").getextrema()
        return low < 255
    return image.mode == "P" and "transparency" in image.info


def paint_border(pen: ImageDraw.ImageDraw, left: float, top: float, right: float, bottom: float, thickness: int, color: tuple) -> None:
    if thickness <= 0 or right - left <= 0 or bottom - top <= 0:
        return
    pen.rectangle([left, top, right, top + thickness], fill=color)
    pen.rectangle([left, bottom - thickness, right, bottom], fill=color)
    pen.rectangle([left, top, left + thickness, bottom], fill=color)
    pen.rectangle([right - thickness, top, right, bottom], fill=color)


def paint_layer(canvas: Image.Image, layer: dict) -> None:
    text = layer["text"]
    if not str(text).strip():
        return
    width, height = canvas.size
    font_size = max(12, int(round(layer["fontSizeRatio"] * width)))
    bold = bool(layer["bold"])
    font = load_font(bold, font_size)
    metrics = FONT_METRICS["bold" if bold else "regular"]
    line_height = max(1, int(round(font_size * metrics["lineHeight"])))
    lines = text.split("\n")
    text_width = max((font.getlength(line) for line in lines), default=0)
    text_height = line_height * len(lines)
    stroke_width = int(round(font_size * layer["strokeRatio"]))
    border_width = int(round(font_size * layer.get("borderRatio", 0))) if layer.get("background") else 0
    pad_x = font_size * 0.16 + stroke_width
    pad_y = font_size * 0.08 + stroke_width
    outer_left = layer["x"] * width
    outer_top = layer["y"] * height
    outer_right = outer_left + text_width + pad_x * 2 + border_width * 2
    outer_bottom = outer_top + text_height + pad_y * 2 + border_width * 2
    crop_left = max(0, math.floor(outer_left - 2))
    crop_top = max(0, math.floor(outer_top - 2))
    crop_right = min(width, math.ceil(outer_right + 2))
    crop_bottom = min(height, math.ceil(outer_bottom + 2))
    if crop_right - crop_left < 2 or crop_bottom - crop_top < 2:
        return

    region = canvas.crop((crop_left, crop_top, crop_right, crop_bottom))
    if region.mode != "RGBA":
        region = region.convert("RGBA")
    overlay = Image.new("RGBA", region.size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(overlay)
    if layer["background"]:
        fill_alpha = int(round(layer.get("backgroundOpacity", 0.5) * 255))
        if fill_alpha > 0:
            pen.rectangle(
                [
                    outer_left + border_width - crop_left,
                    outer_top + border_width - crop_top,
                    outer_right - border_width - crop_left,
                    outer_bottom - border_width - crop_top,
                ],
                fill=(*hex_rgb(layer["backgroundColor"]), fill_alpha),
            )
        if border_width > 0:
            paint_border(
                pen,
                outer_left - crop_left,
                outer_top - crop_top,
                outer_right - crop_left,
                outer_bottom - crop_top,
                border_width,
                (*hex_rgb(layer.get("borderColor", "#111111")), 255),
            )
    stroke = {}
    if stroke_width > 0:
        stroke = {
            "stroke_width": stroke_width,
            "stroke_fill": (*hex_rgb(layer["strokeColor"]), 255),
        }
    pen.multiline_text(
        (outer_left + border_width + pad_x - crop_left, outer_top + border_width + pad_y - crop_top),
        text,
        font=font,
        fill=(*hex_rgb(layer["color"]), 255),
        anchor="la",
        spacing=0,
        align=layer["align"],
        **stroke,
    )
    merged = Image.alpha_composite(region, overlay)
    canvas.paste(merged.convert("RGB") if canvas.mode == "RGB" else merged, (crop_left, crop_top))


def render_job(folder: Path, job: dict) -> Path:
    source = safe_join(folder, job["stored"])
    if not source.is_file():
        raise FileNotFoundError(job["filename"])
    image = open_image(source)
    canvas = None
    try:
        alpha = has_alpha(image)
        canvas = image.convert("RGBA" if alpha else "RGB")
        for layer in job["layers"]:
            paint_layer(canvas, layer)
        renders = folder / "renders"
        renders.mkdir(parents=True, exist_ok=True)
        extension = ".png" if alpha else ".jpg"
        other = renders / f"{job['id']}{'.jpg' if extension == '.png' else '.png'}"
        remove_file(other)
        destination = renders / f"{job['id']}{extension}"
        temporary = destination.with_name(destination.name + ".part")
        try:
            if alpha:
                canvas.save(temporary, format="PNG")
            else:
                try:
                    canvas.save(temporary, format="JPEG", quality=92, subsampling=0)
                except (TypeError, ValueError, OSError):
                    canvas.save(temporary, format="JPEG", quality=92)
            temporary.replace(destination)
        except Exception:
            remove_file(temporary)
            raise
        return destination
    finally:
        if canvas is not None and canvas is not image:
            canvas.close()
        image.close()


def public_image(image: dict, now: float) -> dict:
    remaining = max(0, int(TTL_SECONDS - (now - float(image["createdAt"]))))
    return {
        "id": image["id"],
        "filename": image["filename"],
        "width": image["width"],
        "height": image["height"],
        "bytes": image["bytes"],
        "expiresIn": remaining,
        "previewUrl": f"/media/preview/{image['id']}",
    }


def upsert_output(manifest: dict, path: str, filename: str, kind: str, now: float) -> str:
    for item in manifest["outputs"]:
        if item.get("path") == path:
            item["filename"] = filename
            item["kind"] = kind
            item["createdAt"] = now
            return item["id"]
    token = uuid.uuid4().hex
    manifest["outputs"].append(
        {"id": token, "path": path, "filename": filename, "kind": kind, "createdAt": now}
    )
    return token


def drop_outputs(manifest: dict, kind: str) -> list[str]:
    kept = []
    removed = []
    for item in manifest["outputs"]:
        if item.get("kind") == kind:
            removed.append(item["path"])
        else:
            kept.append(item)
    manifest["outputs"] = kept
    return removed


def import_upload(folder: Path, storage) -> dict:
    if storage is None or not storage.filename:
        raise ValueError("파일이 없습니다.")
    suffix = Path(storage.filename).suffix.lower()
    if suffix in {".heic", ".heif"} and not HEIC_OK:
        raise ValueError("이 컴퓨터에서는 HEIC를 열 수 없습니다. JPG로 바꿔 올려 주세요.")
    storage.stream.seek(0, os.SEEK_END)
    size = storage.stream.tell()
    storage.stream.seek(0)
    if size <= 0:
        raise ValueError("빈 파일입니다.")
    if size > MAX_FILE_BYTES:
        raise ValueError("한 장이 80MB를 넘습니다.")

    with LOCK:
        manifest = load_manifest(folder)
        if len(manifest["images"]) >= MAX_IMAGES:
            raise ValueError(f"사진은 최대 {MAX_IMAGES}장까지 올릴 수 있습니다.")

    image_id = uuid.uuid4().hex
    originals = folder / "originals"
    previews = folder / "previews"
    originals.mkdir(parents=True, exist_ok=True)
    previews.mkdir(parents=True, exist_ok=True)
    temporary = originals / f"{image_id}.part"
    destination = None
    preview_path = previews / f"{image_id}.jpg"
    try:
        storage.save(temporary)
        if temporary.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("한 장이 80MB를 넘습니다.")
        try:
            with Image.open(temporary) as probe:
                image_format = (probe.format or "").upper()
        except (UnidentifiedImageError, OSError) as error:
            raise ValueError("이미지 파일을 열 수 없습니다.") from error
        if image_format not in ALLOWED_FORMATS:
            raise ValueError("지원하지 않는 형식입니다. JPG, PNG, WEBP, GIF, BMP, HEIC를 사용해 주세요.")
        destination = originals / f"{image_id}{ALLOWED_FORMATS[image_format]}"
        temporary.replace(destination)
        image = open_image(destination)
        try:
            width, height = image.size
            image.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE), Image.Resampling.LANCZOS)
            preview = image if image.mode == "RGB" else image.convert("RGB")
            preview.save(preview_path, "JPEG", quality=84)
            if preview is not image:
                preview.close()
        finally:
            image.close()
    except Exception:
        remove_file(temporary)
        if destination is not None:
            remove_file(destination)
        remove_file(preview_path)
        raise

    record = {
        "id": image_id,
        "filename": display_name(storage.filename),
        "stored": rel_path(folder, destination),
        "width": width,
        "height": height,
        "bytes": destination.stat().st_size,
        "createdAt": time.time(),
    }
    with LOCK:
        manifest = load_manifest(folder)
        if len(manifest["images"]) >= MAX_IMAGES:
            remove_file(destination)
            remove_file(preview_path)
            raise ValueError(f"사진은 최대 {MAX_IMAGES}장까지 올릴 수 있습니다.")
        manifest["images"].append(record)
        save_manifest(folder, manifest)
    return record


def delete_image(folder: Path, image_id: str) -> bool:
    removed: list[Path] = []
    with LOCK:
        manifest = load_manifest(folder)
        kept = []
        found = False
        for image in manifest["images"]:
            if image["id"] == image_id:
                found = True
                removed.append(safe_join(folder, image["stored"]))
                removed.append(folder / "previews" / f"{image_id}.jpg")
            else:
                kept.append(image)
        if not found:
            return False
        manifest["images"] = kept
        manifest.get("overlays", {}).pop(image_id, None)
        outputs = []
        for item in manifest["outputs"]:
            stem = Path(item.get("path", "")).stem
            if item.get("kind") == "image" and stem == image_id:
                removed.append(safe_join(folder, item["path"]))
            else:
                outputs.append(item)
        manifest["outputs"] = outputs
        if not kept and not outputs:
            shutil.rmtree(folder, ignore_errors=True)
        else:
            save_manifest(folder, manifest)
    for path in removed:
        remove_file(path)
    return True


def cleanup_expired(now: float | None = None) -> int:
    now = time.time() if now is None else now
    if not DATA_ROOT.exists():
        return 0
    removed = 0
    for folder in list(DATA_ROOT.iterdir()):
        if not folder.is_dir() or not ID_RE.fullmatch(folder.name):
            continue
        removed += cleanup_session(folder, now)
    if removed:
        logger.info("보관 시간이 지난 파일 %s개를 삭제했습니다.", removed)
    return removed


def cleanup_session(folder: Path, now: float) -> int:
    manifest_path = folder / "manifest.json"
    paths: list[Path] = []
    remove_dir = False
    if not manifest_path.is_file():
        born = folder.stat().st_mtime
        if now - born >= TTL_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)
            return 1
        return 0

    with LOCK:
        manifest = load_manifest(folder)
        images = []
        for image in manifest.get("images", []):
            if now - float(image.get("createdAt", 0)) >= TTL_SECONDS:
                try:
                    paths.append(safe_join(folder, image["stored"]))
                except ValueError:
                    pass
                paths.append(folder / "previews" / f"{image['id']}.jpg")
                manifest.get("overlays", {}).pop(image.get("id"), None)
            else:
                images.append(image)
        manifest["images"] = images
        outputs = []
        for item in manifest.get("outputs", []):
            if now - float(item.get("createdAt", 0)) >= TTL_SECONDS:
                try:
                    paths.append(safe_join(folder, item["path"]))
                except ValueError:
                    pass
            else:
                outputs.append(item)
        manifest["outputs"] = outputs
        keep_rel = {image["stored"] for image in images}
        keep_rel.update(item["path"] for item in outputs)
        keep_rel.update(f"previews/{image['id']}.jpg" for image in images)
        if not images and not outputs and now - float(manifest.get("createdAt", now)) >= TTL_SECONDS:
            remove_dir = True
        else:
            save_manifest(folder, manifest)

    if remove_dir:
        shutil.rmtree(folder, ignore_errors=True)
        return 1

    for path in paths:
        if path.exists():
            remove_file(path)
    orphan_count = 0
    for path in folder.rglob("*"):
        if not path.is_file() or path.name in {"manifest.json", "manifest.json.tmp"}:
            continue
        relative = path.relative_to(folder).as_posix()
        if relative in keep_rel:
            continue
        try:
            born = path.stat().st_ctime
        except OSError:
            continue
        if now - born >= TTL_SECONDS:
            remove_file(path)
            orphan_count += 1
    return len(paths) + orphan_count


def unique_name(stem: str, extension: str, used: set[str]) -> str:
    candidate = f"{stem}{extension}"
    number = 2
    while candidate.lower() in used:
        candidate = f"{stem}_{number}{extension}"
        number += 1
    used.add(candidate.lower())
    return candidate


def limits_payload() -> dict:
    return {
        "maxImages": MAX_IMAGES,
        "maxFileBytes": MAX_FILE_BYTES,
        "maxFileMb": MAX_FILE_BYTES // (1024 * 1024),
        "ttlSeconds": TTL_SECONDS,
    }


@app.get("/health")
def health():
    return jsonify(ok=True)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/favicon.ico")
def favicon():
    return ("", 204)


@app.get("/api/state")
def state():
    now = time.time()
    folder = session_dir(False)
    if (folder / "manifest.json").is_file():
        with LOCK:
            manifest = load_manifest(folder)
    else:
        manifest = empty_manifest()
    images = [public_image(image, now) for image in manifest.get("images", [])]
    valid = {image["id"] for image in images}
    overlays = {key: value for key, value in manifest.get("overlays", {}).items() if key in valid}
    return jsonify(images=images, overlays=overlays, fontMetrics=FONT_METRICS, limits=limits_payload())


@app.post("/api/upload")
def upload():
    uploads = request.files.getlist("files")
    if not uploads:
        return jsonify(error="파일이 없습니다."), 400
    folder = session_dir(True)
    if not (folder / "manifest.json").is_file():
        with LOCK:
            if not (folder / "manifest.json").is_file():
                save_manifest(folder, empty_manifest())
    created = []
    errors = []
    for storage in uploads:
        name = display_name(getattr(storage, "filename", "") or "photo")
        try:
            created.append(public_image(import_upload(folder, storage), time.time()))
        except ValueError as error:
            errors.append({"filename": name, "error": str(error)})
        except Exception:
            logger.exception("upload failed")
            errors.append({"filename": name, "error": "이 파일은 처리하지 못했습니다."})
    status = 200 if created or errors else 400
    return jsonify(images=created, errors=errors), status


@app.put("/api/overlays")
def save_overlays():
    payload = request.get_json(silent=True) or {}
    folder = session_dir(False)
    if not (folder / "manifest.json").is_file():
        return jsonify(ok=True)
    with LOCK:
        manifest = load_manifest(folder)
        valid = {image["id"] for image in manifest["images"]}
        manifest["overlays"] = normalize_overlays(payload.get("overlays"), valid)
        save_manifest(folder, manifest)
    return jsonify(ok=True)


@app.delete("/api/images/<image_id>")
def remove_image(image_id: str):
    if not ID_RE.fullmatch(image_id):
        return jsonify(error="사진을 찾을 수 없습니다."), 404
    folder = session_dir(False)
    if not (folder / "manifest.json").is_file() or not delete_image(folder, image_id):
        return jsonify(error="사진을 찾을 수 없습니다."), 404
    return jsonify(ok=True)


@app.get("/media/preview/<image_id>")
def preview(image_id: str):
    if not ID_RE.fullmatch(image_id):
        abort(404)
    path = session_dir(False) / "previews" / f"{image_id}.jpg"
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype="image/jpeg", max_age=3600)


@app.post("/api/download")
def prepare_download():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="요청 형식이 올바르지 않습니다."), 400
    mode = payload.get("mode")
    if mode not in ("single", "zip", "files"):
        return jsonify(error="저장 방식이 올바르지 않습니다."), 400
    folder = session_dir(False)
    if not (folder / "manifest.json").is_file():
        return jsonify(error="사진을 찾을 수 없습니다. 보관 시간이 지났으면 다시 올려 주세요."), 404

    with LOCK:
        manifest = load_manifest(folder)
        images = {image["id"]: image for image in manifest["images"]}
        if mode == "single":
            image_id = payload.get("imageId")
            if image_id not in images:
                return jsonify(error="사진을 찾을 수 없습니다. 보관 시간이 지났으면 다시 올려 주세요."), 404
            targets = [images[image_id]]
        else:
            targets = list(manifest["images"])
            if not targets:
                return jsonify(error="저장할 사진이 없습니다."), 400
        overlays = normalize_overlays(payload.get("overlays"), set(images))
        manifest["overlays"] = overlays
        save_manifest(folder, manifest)
        jobs = [
            {
                "id": image["id"],
                "filename": image["filename"],
                "stored": image["stored"],
                "layers": overlays.get(image["id"], []),
            }
            for image in targets
        ]

    rendered: list[tuple[dict, Path]] = []
    warnings = []
    for job in jobs:
        try:
            rendered.append((job, render_job(folder, job)))
        except Exception:
            logger.exception("render failed")
            warnings.append(f"{job['filename']}: 만들지 못했습니다.")
    if not rendered:
        return jsonify(error="이미지를 만들지 못했습니다.", warnings=warnings), 500

    now = time.time()
    if mode == "single":
        job, path = rendered[0]
        filename = f"{file_stem(job['filename'])}{path.suffix.lower()}"
        with LOCK:
            manifest = load_manifest(folder)
            token = upsert_output(manifest, rel_path(folder, path), filename, "image", now)
            save_manifest(folder, manifest)
        return jsonify(url=f"/media/file/{token}", filename=filename, warnings=warnings)

    if mode == "files":
        used: set[str] = set()
        files = []
        with LOCK:
            manifest = load_manifest(folder)
            for job, path in rendered:
                filename = unique_name(file_stem(job["filename"]), path.suffix.lower(), used)
                token = upsert_output(manifest, rel_path(folder, path), filename, "image", now)
                files.append({"url": f"/media/file/{token}", "filename": filename})
            save_manifest(folder, manifest)
        return jsonify(files=files, warnings=warnings)

    zip_id = uuid.uuid4().hex
    zip_path = folder / "downloads" / f"{zip_id}.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    with ZipFile(zip_path, "w", compression=ZIP_STORED) as archive:
        for job, path in rendered:
            archive.write(path, arcname=unique_name(file_stem(job["filename"]), path.suffix.lower(), used))
    filename = "글자넣은_사진.zip"
    with LOCK:
        manifest = load_manifest(folder)
        old_zips = []
        for relative in drop_outputs(manifest, "zip"):
            try:
                old_zips.append(safe_join(folder, relative))
            except ValueError:
                continue
        for job, path in rendered:
            output_name = f"{file_stem(job['filename'])}{path.suffix.lower()}"
            upsert_output(manifest, rel_path(folder, path), output_name, "image", now)
        token = upsert_output(manifest, rel_path(folder, zip_path), filename, "zip", now)
        save_manifest(folder, manifest)
    for old in old_zips:
        if old != zip_path:
            remove_file(old)
    return jsonify(url=f"/media/file/{token}", filename=filename, warnings=warnings)


@app.get("/media/file/<token>")
def download_ready(token: str):
    if not ID_RE.fullmatch(token):
        abort(404)
    folder = session_dir(False)
    if not (folder / "manifest.json").is_file():
        abort(404)
    with LOCK:
        manifest = load_manifest(folder)
    match = next((item for item in manifest.get("outputs", []) if item.get("id") == token), None)
    if not match:
        abort(404)
    try:
        path = safe_join(folder, match["path"])
    except ValueError:
        abort(404)
    if not path.is_file():
        abort(404)
    if match.get("kind") == "zip":
        mime = "application/zip"
    elif path.suffix.lower() == ".png":
        mime = "image/png"
    else:
        mime = "image/jpeg"
    return send_file(path, mimetype=mime, as_attachment=True, download_name=match["filename"], max_age=0)


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error="한 번에 올릴 수 있는 용량을 넘었습니다. 나눠서 올려 주세요."), 413


@app.errorhandler(Exception)
def handle_error(error):
    if isinstance(error, HTTPException):
        return error
    logger.exception("request failed")
    return jsonify(error="처리 중 오류가 났습니다."), 500


@app.after_request
def api_cache(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


_cleanup_started = False


def start_cleanup() -> None:
    global _cleanup_started
    if _cleanup_started:
        return
    _cleanup_started = True

    def loop():
        while True:
            try:
                cleanup_expired()
            except Exception:
                logger.exception("cleanup failed")
            time.sleep(CLEANUP_INTERVAL)

    threading.Thread(target=loop, name="addtext-cleanup", daemon=True).start()


def lan_ip() -> str | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def free_port(start: int = 5000) -> int:
    for port in range(start, start + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port
    raise SystemExit("사용할 수 있는 포트가 없습니다.")


def listen_port() -> int:
    raw = os.environ.get("PORT", "").strip()
    if not raw:
        return free_port()
    try:
        port = int(raw)
    except ValueError as error:
        raise SystemExit("PORT 값이 올바르지 않습니다.") from error
    if not 1 <= port <= 65535:
        raise SystemExit("PORT 값이 올바르지 않습니다.")
    return port


def console(text: str) -> None:
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("utf-8", "replace").decode("utf-8"), flush=True)


try:
    cleanup_expired()
except Exception:
    logger.exception("cleanup failed")
start_cleanup()


if __name__ == "__main__":
    try:
        import sys

        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    port = listen_port()
    in_docker = Path("/.dockerenv").exists()
    local = f"http://127.0.0.1:{port}"
    network = None if in_docker else lan_ip()
    console("")
    console("사진에 글자")
    console(f"  이 컴퓨터    {local}")
    if network:
        console(f"  폰에서 열기  http://{network}:{port}")
    console("  올린 사진과 글자를 넣은 이미지는 1시간 뒤 삭제됩니다.")
    console("  앱이 꺼져 있었다면, 다시 켤 때 시간이 지난 파일부터 지웁니다.")
    console(f"  저장 위치    {DATA_ROOT}")
    if not HEIC_OK:
        console("  HEIC는 열 수 없습니다. JPG, PNG, WEBP를 사용해 주세요.")
    console("")
    app.run(host="0.0.0.0", port=port, threaded=True, use_reloader=False)
