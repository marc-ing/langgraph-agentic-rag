from io import BytesIO

import pytest

from app.modules.ingestion.normalized import BlockType
from app.modules.ingestion.parsers import (
    DocumentParseError,
    MarkdownParser,
    ParseSource,
)


def source() -> ParseSource:
    return ParseSource(
        document_id="document-id",
        document_version_id="version-id",
        original_filename="研发手册.md",
        content_type="text/markdown",
        sha256="a" * 64,
    )


def test_markdown_parser_preserves_structure_and_source_lines():
    content = """# 产品说明

第一段分成
两行。

## 功能
- 权限过滤
1. 引用校验

> 仅返回授权内容

![架构图](images/architecture.png)

```python
print("permission-aware")
```
""".encode()

    result = MarkdownParser().parse(BytesIO(content), source=source())
    parsed = result.document

    assert result.assets == ()
    assert parsed.schema_version == 1
    assert parsed.parser_tool == "parse_markdown"
    assert [block.block_type for block in parsed.blocks] == [
        BlockType.HEADING,
        BlockType.PARAGRAPH,
        BlockType.HEADING,
        BlockType.LIST_ITEM,
        BlockType.LIST_ITEM,
        BlockType.QUOTE,
        BlockType.IMAGE_REFERENCE,
        BlockType.CODE,
    ]
    assert parsed.blocks[1].text == "第一段分成 两行。"
    assert parsed.blocks[1].heading_path == ("产品说明",)
    assert parsed.blocks[3].heading_path == ("产品说明", "功能")
    assert parsed.blocks[6].reference == "images/architecture.png"
    assert parsed.blocks[7].text == 'print("permission-aware")'
    assert parsed.blocks[0].source.line_start == 1
    assert parsed.blocks[1].source.line_end == 4


def test_markdown_parser_accepts_utf8_bom_and_empty_document():
    parsed = MarkdownParser().parse(
        BytesIO(b"\xef\xbb\xbf"),
        source=source(),
    ).document

    assert parsed.blocks == ()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\xff\xfe", "valid UTF-8"),
        (b"```python\nprint('x')", "unclosed code fence"),
    ],
)
def test_markdown_parser_rejects_unsafe_or_incomplete_input(content, message):
    with pytest.raises(DocumentParseError, match=message):
        MarkdownParser().parse(BytesIO(content), source=source())
