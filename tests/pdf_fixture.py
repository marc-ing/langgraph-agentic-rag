import zlib


def build_pdf(*, with_text: bool, full_page_image: bool = False) -> bytes:
    width = 20
    height = 20
    pixels = bytes([220, 30, 30]) * width * height
    compressed_image = zlib.compress(pixels)
    image_width = 612 if full_page_image else 120
    image_height = 792 if full_page_image else 80
    image_x = 0 if full_page_image else 72
    image_y = 0 if full_page_image else 560
    text_operation = (
        "BT /F1 18 Tf 72 720 Td (Permission aware PDF) Tj ET\n"
        if with_text
        else ""
    )
    content = (
        text_operation
        + f"q {image_width} 0 0 {image_height} {image_x} {image_y} cm /Im1 Do Q\n"
    ).encode("ascii")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> "
            b"/XObject << /Im1 5 0 R >> >> /Contents 6 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            b"<< /Type /XObject /Subtype /Image "
            + f"/Width {width} /Height {height} ".encode("ascii")
            + b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
            + f"/Length {len(compressed_image)} >>\nstream\n".encode("ascii")
            + compressed_image
            + b"\nendstream"
        ),
        (
            f"<< /Length {len(content)} >>\nstream\n".encode("ascii")
            + content
            + b"endstream"
        ),
    ]

    output = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")

    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(output)
