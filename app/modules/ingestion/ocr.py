from dataclasses import dataclass
from io import BytesIO
import math
import os
from statistics import fmean
from typing import Protocol

from PIL import Image, UnidentifiedImageError


class OcrProviderError(RuntimeError):
    """Raised when OCR cannot safely produce a complete result."""


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float
    bbox: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("OCR line text cannot be blank")
        if not 0 <= self.confidence <= 1:
            raise ValueError("OCR line confidence must be between 0 and 1")
        x0, y0, x1, y1 = self.bbox
        if not all(math.isfinite(value) for value in self.bbox):
            raise ValueError("OCR line bbox must contain finite values")
        if x1 < x0 or y1 < y0:
            raise ValueError("OCR line bbox is invalid")


@dataclass(frozen=True)
class OcrResult:
    provider: str
    model: str
    lines: tuple[OcrLine, ...]

    def __post_init__(self) -> None:
        if not self.provider.strip() or not self.model.strip():
            raise ValueError("OCR provider and model cannot be blank")

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def mean_confidence(self) -> float | None:
        if not self.lines:
            return None
        return round(fmean(line.confidence for line in self.lines), 6)


class OcrProvider(Protocol):
    name: str

    def recognize(self, *, content: bytes, content_type: str) -> OcrResult: ...


class RapidOcrProvider:
    """Offline Chinese/English OCR backed by RapidOCR and ONNX Runtime."""

    name = "rapidocr"
    model = "PP-OCRv6-small-ch-en"

    def __init__(
        self,
        *,
        min_confidence: float,
        max_image_pixels: int,
    ) -> None:
        if not 0 <= min_confidence <= 1:
            raise ValueError("OCR confidence threshold must be between 0 and 1")
        if max_image_pixels <= 0:
            raise ValueError("OCR image pixel limit must be positive")
        self._min_confidence = min_confidence
        self._max_image_pixels = max_image_pixels
        self._engine = None

    def recognize(self, *, content: bytes, content_type: str) -> OcrResult:
        if not content or not content_type.startswith("image/"):
            raise OcrProviderError("OCR input must be a non-empty image")
        try:
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                image.verify()
        except (UnidentifiedImageError, OSError) as exc:
            raise OcrProviderError("OCR input image is invalid") from exc
        if width * height > self._max_image_pixels:
            raise OcrProviderError("OCR input image exceeds the pixel limit")

        try:
            result = self._get_engine()(content, text_score=self._min_confidence)
        except Exception as exc:
            raise OcrProviderError("RapidOCR inference failed") from exc

        boxes = result.boxes
        texts = result.txts or ()
        scores = result.scores or ()
        if boxes is None:
            return OcrResult(provider=self.name, model=self.model, lines=())
        if len(boxes) != len(texts) or len(texts) != len(scores):
            raise OcrProviderError("RapidOCR returned inconsistent line results")

        lines = tuple(
            OcrLine(
                text=str(text).strip(),
                confidence=round(float(score), 6),
                bbox=_polygon_bbox(box),
            )
            for box, text, score in zip(boxes, texts, scores, strict=True)
            if str(text).strip() and float(score) >= self._min_confidence
        )
        return OcrResult(provider=self.name, model=self.model, lines=lines)

    def _get_engine(self):
        if self._engine is None:
            # Official ONNX Runtime wheels enable telemetry by default. The
            # knowledge-base worker must not emit usage data or persist a
            # device identifier when processing enterprise documents.
            os.environ["ORT_DISABLE_TELEMETRY"] = "1"
            try:
                from rapidocr import RapidOCR
            except ImportError as exc:
                raise OcrProviderError(
                    "RapidOCR dependencies are not installed"
                ) from exc
            self._engine = RapidOCR()
        return self._engine


def _polygon_bbox(points) -> tuple[float, float, float, float]:
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except (IndexError, TypeError, ValueError) as exc:
        raise OcrProviderError("RapidOCR returned an invalid text bbox") from exc
    if not xs or not ys:
        raise OcrProviderError("RapidOCR returned an empty text bbox")
    return tuple(round(value, 3) for value in (min(xs), min(ys), max(xs), max(ys)))
