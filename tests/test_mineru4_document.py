from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from pdf2html.bundle import build_bundle
from pdf2html.bundle_verify import verify_bundle
from pdf2html.document import build_document
from pdf2html.headings import normalize_heading_structure
from pdf2html.models import Document, DocumentBlock, PaperMetadata, SourceReference
from pdf2html.render import render_markdown
from pdf2html.verify import structure_report


def spans(value: str) -> list[dict[str, str]]:
    return [{"type": "text", "content": value}]


def build_test_document(path: Path, pages: list[object]) -> Document:
    path.write_text(json.dumps(pages), encoding="utf-8")
    return build_document(
        job_id="mineru4",
        metadata=PaperMetadata(title="Sample paper"),
        source=SourceReference(
            library_prefix="users/0",
            item_key="ABCD2345",
            item_version=1,
            attachment_key="EFGH6789",
            attachment_version=1,
            original_path="source.pdf",
            sha256="a" * 64,
        ),
        content_list_path=path,
    )


def test_current_content_list_preserves_document_content(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    for name in ("equation.png", "table source.png"):
        Image.new("RGB", (20, 10)).save(images / name)
    url = "https://example.com/reference(v4)"
    content = tmp_path / "content_list_v2.json"
    document = build_test_document(content, [
        [
            {"type": "paragraph", "content": {"paragraph_content": [
                {"type": "text", "content": "See "},
                {
                    "type": "hyperlink",
                    "content": "Rule [x] `opt` and x_i",
                    "children": [
                        {"type": "text", "content": "Rule [x] "},
                        {"type": "code_inline", "content": "`opt`"},
                        {"type": "text", "content": " and "},
                        {"type": "equation_inline", "content": "x_i"},
                    ],
                    "url": url,
                },
                {"type": "text", "content": "."},
            ]}},
            {"type": "index", "content": {"list_type": "text_list", "list_items": [
                {"item_type": "text", "item_content": spans("Introduction")},
                {"item_type": "text", "item_content": spans("Results")},
            ]}},
        ],
        [],
        [
            {"type": "page_aside_text", "content": {
                "page_aside_text_content": spans("A margin note"),
            }},
            {"type": "page_footnote", "content": {"page_footnote_content": [
                {"type": "text", "style": ["superscript"], "content": "2"},
                {"type": "text", "content": "A footnote"},
            ]}},
            {"type": "equation_interline", "content": {
                "math_content": "", "image_source": {"path": "images/equation.png"},
            }},
            {"type": "table", "content": {
                "html": '<table class="grid">\n\n'
                '<tr><td colspan="2"><b>Mean</b> &amp; n<sup>2</sup></td></tr></table>',
                "table_caption": spans("Table 1. Values"),
            }},
            {"type": "table", "content": {
                "html": '<table><tr><td><img src="images/inline.png"></td></tr></table>',
                "image_source": {"path": "images/table%20source.png"},
                "table_caption": spans("Table 2. Source crop"),
                "table_footnote": spans("Original media"),
            }},
        ],
    ])

    paragraph, index, equation, table, table_image = document.blocks
    assert index.kind == "list"
    assert index.source == "- Introduction\n- Results"
    assert [(note.marker, note.page, note.source) for note in document.endnotes] == [
        ("", 2, "A margin note"),
        ("2", 2, "A footnote"),
    ]
    assert [equation.kind, table.kind, table_image.kind] == ["figure", "table", "figure"]
    assert equation.extra["mineru_type"] == "equation_interline"
    assert equation.asset == "images/equation.png"
    assert table.source == '<table>\n<tr><td colspan="2">Mean &amp; n$^{2}$</td></tr></table>'
    assert table_image.extra["mineru_type"] == "table"
    assert table_image.asset == "images/table source.png"
    assert table_image.caption_source == "Table 2. Source crop"
    assert table_image.footnote_source == "Original media"
    assert table_image.page == 2
    paragraph_segment = next(item for item in document.segments if item.id == paragraph.segment_id)
    assert {"`` `opt` ``", "$x_i$", url}.issubset(paragraph_segment.protected)
    rendered = render_markdown(paragraph.source)
    assert f'href="{url}"' in rendered
    assert "Rule [x] <code>`opt`</code>" in rendered
    assert structure_report(document)["status"] == "passed"
    result = build_bundle(
        document,
        {segment.id: segment.source for segment in document.segments},
        content_list_path=content,
        library_root=tmp_path / "library",
    )
    assert verify_bundle(result.bundle_path)["status"] == "passed"


@pytest.mark.parametrize("possible_match", [True, False])
def test_mineru4_heading_splits_require_matching_pdf_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, possible_match: bool
) -> None:
    middle = tmp_path / "middle_json.json"
    source = tmp_path / "source.pdf"
    titles: list[tuple[str, list[float]]] = [
        ("Main A", [150, 10, 250, 30]),
        ("Sub A", [0, 40, 100, 60]),
        ("Main B Sub B", [0, 70, 250, 110]),
    ]
    middle.write_text(json.dumps({
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "pages": [{"page_idx": 0, "blocks": [
            {"type": "paragraph_title", "level": 2, "content": spans(text),
             "bbox": [coordinate / 1000 for coordinate in bbox]}
            for text, bbox in titles
        ]}],
    }), encoding="utf-8")
    lines = [
        ("Main A", [150, 10, 250, 30]),
        ("Sub A", [0, 40, 100, 60]),
        ("Main B", [150, 70, 250, 85]),
        ("Sub B" if possible_match else "Sub C", [0, 90, 100, 105]),
    ]
    xml = ['<html xmlns="http://www.w3.org/1999/xhtml"><body><page width="1000" height="1000">']
    for text, (left, top, right, bottom) in lines:
        xml.append(f'<line xMin="{left}" yMin="{top}" xMax="{right}" yMax="{bottom}">')
        xml.extend(f"<word>{word}</word>" for word in text.split())
        xml.append("</line>")
    xml.append('<line xMin="10" yMin="600" xMax="25" yMax="620"><word>\x12\x13</word></line>')
    xml.append("</page></body></html>")

    def extract(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert "-bbox-layout" in command
        assert command[-2:] == [str(source), "-"]
        return subprocess.CompletedProcess(command, 0, stdout="".join(xml).encode())

    monkeypatch.setattr("pdf2html.headings.shutil.which", lambda _name: "pdftotext")
    monkeypatch.setattr("pdf2html.headings.subprocess.run", extract)
    blocks = [
        DocumentBlock(id="body", kind="paragraph", page=0, source="Body", bbox=[0, 0, 400, 500])
    ]
    blocks.extend(
        DocumentBlock(id=f"title{index}", kind="heading", page=0, level=2, source=text, bbox=bbox)
        for index, (text, bbox) in enumerate(titles)
    )
    result, info = normalize_heading_structure(
        blocks, metadata=PaperMetadata(title="Paper"), middle_json_path=middle, source_pdf=source,
    )

    if possible_match:
        assert [(block.source, block.level) for block in result[-2:]] == [
            ("Main B", 2), ("Sub B", 3)
        ]
        assert info["automatic_heading_splits"] == 1
    else:
        assert result[-1].source == "Main B Sub B"
        assert info["automatic_heading_splits"] == 0
        assert any("Matched 2 of 3" in warning for warning in info["heading_warnings"])
