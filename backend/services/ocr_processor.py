"""Image preparation + Mistral OCR."""
import asyncio
import base64
import io
import logging
from dataclasses import dataclass

import cv2
import numpy as np
from langsmith import traceable
from mistralai.client import Mistral
from mistralai.client.utils import BackoffStrategy, RetryConfig
from PIL import Image, ImageOps

from config import Settings

logger = logging.getLogger(__name__)

MAX_SIDE = 2400        # longest side sent to OCR (px)
MIN_SIDE = 1000        # small receipts are upscaled to at least this
MAX_SKEW_DEG = 10.0    # larger angles are more likely layout than skew
MIN_SKEW_DEG = 0.5
LOW_CONTRAST_STD = 45  # grayscale std below which CLAHE is applied


class OCRError(Exception):
    pass


@dataclass
class OCRPage:
    index: int                 # 0-indexed page
    markdown: str
    confidence: float | None   # mean token confidence reported by Mistral


# ---------------------------------------------------------------- preprocessing

def _estimate_skew(gray: np.ndarray) -> float:
    """Rotation in degrees (cv2 convention) that straightens the text, 0 if unsure."""
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    # Join characters into text lines so the fitted rectangle follows them.
    binary = cv2.dilate(binary, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
    coords = cv2.findNonZero(binary)
    if coords is None or len(coords) < 100:
        return 0.0
    angle = cv2.minAreaRect(coords)[-1]   # OpenCV >= 4.5: (0, 90]
    if angle > 45:
        angle -= 90
    return angle if MIN_SKEW_DEG <= abs(angle) <= MAX_SKEW_DEG else 0.0


def _rotate(img: np.ndarray, angle: float) -> np.ndarray:
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


def prepare_image(image: Image.Image) -> Image.Image:
    """Normalise an invoice photo/scan for OCR."""
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        bg = Image.new("RGB", image.size, "white")
        bg.paste(image, mask=image.split()[-1])
        image = bg
    rgb = np.array(image.convert("RGB"))

    # Resize: upscale tiny receipts, cap huge photos.
    h, w = rgb.shape[:2]
    scale = min(MAX_SIDE / max(h, w), max(1.0, MIN_SIDE / max(h, w)))
    if scale != 1.0:
        interp = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
        rgb = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=interp)

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    angle = _estimate_skew(gray)
    if angle:
        rgb = _rotate(rgb, angle)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    # Lift faded thermal receipts / dim photos; leaves good scans untouched.
    if gray.std() < LOW_CONTRAST_STD:
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
        lab[..., 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[..., 0])
        rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)

    return Image.fromarray(rgb)


def _data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _image_data_url(image: Image.Image) -> str:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92, optimize=True)
    return _data_url(buf.getvalue(), "image/jpeg")


def _no_binary(inputs: dict) -> dict:
    """Keep image/PDF payloads out of LangSmith traces."""
    return {k: v for k, v in inputs.items() if k not in ("self", "image", "pdf_bytes")}


# ---------------------------------------------------------------- Mistral OCR -------------------------------------------------

class OCRProcessor:
    def __init__(self, settings: Settings):
        self.model = settings.ocr_model
        self.timeout_ms = settings.ocr_timeout_ms
        self.client = Mistral(
            api_key=settings.mistral_api_key,
            retry_config=RetryConfig("backoff", BackoffStrategy(1000, 15000, 2.0, 60000), True),
        )
        self._sem = asyncio.Semaphore(settings.ocr_max_concurrency)

    async def _ocr(self, document: dict, pages: list[int] | None = None) -> list[OCRPage]:
        async with self._sem:
            try:
                resp = await self.client.ocr.process_async(
                    model=self.model,
                    document=document,
                    pages=pages,
                    confidence_scores_granularity="page",
                    timeout_ms=self.timeout_ms,
                )
            except Exception as e:
                raise OCRError(f"Mistral OCR failed: {e}") from e
        return [
            OCRPage(
                index=p.index,
                markdown=p.markdown or "",
                confidence=getattr(p.confidence_scores, "average_page_confidence_score", None),
            )
            for p in resp.pages
        ]

    @traceable(run_type="tool", name="mistral_ocr_image", process_inputs=_no_binary)
    async def ocr_image(self, image: Image.Image, preprocess: bool = True) -> OCRPage:
        if preprocess:
            image = await asyncio.to_thread(prepare_image, image)
        pages = await self._ocr({"type": "image_url", "image_url": _image_data_url(image)})
        if not pages or not pages[0].markdown.strip():
            raise OCRError("Aucun texte détecté dans l'image")
        return pages[0]

    @traceable(run_type="tool", name="mistral_ocr_pdf", process_inputs=_no_binary)
    async def ocr_pdf(self, pdf_bytes: bytes, pages: list[int] | None = None) -> list[OCRPage]:
        """OCR selected 0-indexed pages of a PDF (all pages if None)."""
        doc = {"type": "document_url", "document_url": _data_url(pdf_bytes, "application/pdf")}
        return await self._ocr(doc, pages)
