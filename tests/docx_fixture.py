import base64
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def build_docx_with_image() -> bytes:
    package_relationships_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rIdDocument"
  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
  Target="word/document.xml"/>
</Relationships>"""
    document_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
 xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
 <w:body>
  <w:p>
   <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
   <w:r><w:t>权限架构</w:t></w:r>
  </w:p>
  <w:p>
   <w:r><w:t>图片前说明。</w:t></w:r>
   <w:r><w:drawing><wp:inline>
    <wp:docPr id="1" name="Architecture" descr="权限架构图"/>
    <a:graphic><a:graphicData><pic:pic><pic:blipFill>
     <a:blip r:embed="rIdImage1"/>
    </pic:blipFill></pic:pic></a:graphicData></a:graphic>
   </wp:inline></w:drawing></w:r>
   <w:r><w:t>图片后说明。</w:t></w:r>
  </w:p>
  <w:tbl>
   <w:tr>
    <w:tc><w:p><w:r><w:t>角色</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>权限</w:t></w:r></w:p></w:tc>
   </w:tr>
   <w:tr>
    <w:tc><w:p><w:r><w:t>研发</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>读取</w:t></w:r></w:p></w:tc>
   </w:tr>
  </w:tbl>
 </w:body>
</w:document>"""
    relationships_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rIdImage1"
  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
  Target="media/image1.png"/>
 <Relationship Id="rIdStyles"
  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"
  Target="styles.xml"/>
</Relationships>"""
    content_types_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="xml" ContentType="application/xml"/>
 <Default Extension="png" ContentType="image/png"/>
 <Override PartName="/word/document.xml"
  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
 <Override PartName="/word/styles.xml"
  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""
    styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:style w:type="paragraph" w:styleId="Heading1">
  <w:name w:val="heading 1"/>
  <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
 </w:style>
</w:styles>"""

    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", content_types_xml)
        package.writestr("_rels/.rels", package_relationships_xml)
        package.writestr("word/document.xml", document_xml)
        package.writestr("word/_rels/document.xml.rels", relationships_xml)
        package.writestr("word/styles.xml", styles_xml)
        package.writestr("word/media/image1.png", ONE_PIXEL_PNG)
    return output.getvalue()
