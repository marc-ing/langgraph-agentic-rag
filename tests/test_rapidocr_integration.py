import os
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
import pytest

from app.modules.ingestion.ocr import RapidOcrProvider


pytestmark = pytest.mark.ocr_integration


def test_real_rapidocr_reads_generated_english_text(monkeypatch, tmp_path):
    if os.getenv("RAG_RUN_OCR_TESTS") != "1":
        pytest.skip("set RAG_RUN_OCR_TESTS=1 to run local RapidOCR inference")

    monkeypatch.chdir(tmp_path)
    # Even a conflicting host setting must not re-enable telemetry for
    # enterprise document processing.
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "0")
    image = Image.new("RGB", (900, 220), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=72)
    draw.text((30, 55), "PERMISSION RAG 2026", fill="black", font=font)
    buffer = BytesIO()
    image.save(buffer, "PNG")

    result = RapidOcrProvider(
        min_confidence=0.5,
        max_image_pixels=1_000_000,
    ).recognize(content=buffer.getvalue(), content_type="image/png")

    assert "PERMISSION" in result.text.upper()
    assert "RAG" in result.text.upper()
    assert result.mean_confidence is not None
    assert result.mean_confidence >= 0.5
    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
    assert not (tmp_path / ":memory:.ses").exists()
