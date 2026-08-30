from io import BytesIO

from PIL import Image

from app.modules.ingestion.ocr import OcrLine, OcrResult


class FakeOcrProvider:
    name = "fake-ocr"

    def recognize(self, *, content: bytes, content_type: str) -> OcrResult:
        assert content_type.startswith("image/")
        with Image.open(BytesIO(content)) as image:
            width, height = image.size
        return OcrResult(
            provider=self.name,
            model="fake-ocr-v1",
            lines=(
                OcrLine(
                    text="权限 OCR 已完成",
                    confidence=0.98,
                    bbox=(0.0, 0.0, float(width), float(height)),
                ),
            ),
        )
