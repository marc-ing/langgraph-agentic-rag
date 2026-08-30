from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from app.modules.ingestion.ocr import (
    OcrLine,
    OcrProviderError,
    OcrResult,
    RapidOcrProvider,
)


def png_bytes(*, width: int = 320, height: int = 120) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_ocr_result_exposes_text_and_mean_confidence():
    result = OcrResult(
        provider="test",
        model="test-v1",
        lines=(
            OcrLine("first", 0.8, (1, 2, 3, 4)),
            OcrLine("second", 1.0, (5, 6, 7, 8)),
        ),
    )

    assert result.text == "first\nsecond"
    assert result.mean_confidence == 0.9


def test_rapidocr_provider_normalizes_polygons_and_filters_confidence():
    provider = RapidOcrProvider(min_confidence=0.7, max_image_pixels=1_000_000)
    provider._engine = lambda content, text_score: SimpleNamespace(
        boxes=(
            ((10, 20), (110, 18), (112, 50), (8, 52)),
            ((0, 0), (20, 0), (20, 10), (0, 10)),
        ),
        txts=("allowed", "filtered"),
        scores=(0.95, 0.4),
    )

    result = provider.recognize(
        content=png_bytes(),
        content_type="image/png",
    )

    assert result.provider == "rapidocr"
    assert result.model == "PP-OCRv6-small-ch-en"
    assert len(result.lines) == 1
    assert result.lines[0].text == "allowed"
    assert result.lines[0].bbox == (8.0, 18.0, 112.0, 52.0)
    assert result.lines[0].confidence == 0.95


def test_rapidocr_provider_rejects_invalid_and_oversized_images():
    provider = RapidOcrProvider(min_confidence=0.5, max_image_pixels=10_000)

    with pytest.raises(OcrProviderError, match="invalid"):
        provider.recognize(content=b"not-an-image", content_type="image/png")
    with pytest.raises(OcrProviderError, match="pixel limit"):
        provider.recognize(
            content=png_bytes(width=101, height=100),
            content_type="image/png",
        )
