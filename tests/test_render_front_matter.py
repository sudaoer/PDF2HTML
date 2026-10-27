from pathlib import Path

import pytest

from pdf2html.models import Document, DocumentBlock, PaperMetadata, SourceReference
from pdf2html.render import build_layout_preview


@pytest.mark.parametrize("introduction", ["Introduction", "1. Introduction"])
def test_preview_preserves_independent_sections_before_introduction(
    tmp_path: Path, introduction: str
) -> None:
    def block(
        block_id: str, kind: str, source: str, level: int = 0, role: str = ""
    ) -> DocumentBlock:
        return DocumentBlock(
            id=block_id,
            kind=kind,
            source=source,
            level=level,
            page=0,
            extra={"front_matter_role": role} if role else {},
        )

    document = Document(
        job_id="context-job",
        metadata=PaperMetadata(title="Context paper", abstract="Summary text."),
        source=SourceReference(
            library_prefix="users/0",
            item_key="ABCD2345",
            item_version=1,
            attachment_key="EFGH6789",
            attachment_version=1,
            original_path="paper.pdf",
            sha256="a" * 64,
        ),
        blocks=[
            block("title", "heading", "Context paper", 1, "document_title"),
            block("article-info", "heading", "ARTICLE INFO", 2),
            block("summary", "heading", "Summary", 2),
            block("summary-text", "paragraph", "Summary text."),
            block("context", "heading", "Research in context", 2),
            block("evidence", "heading", "Evidence before this study", 3),
            block("evidence-text", "paragraph", "Prior evidence."),
            block("value", "heading", "Added value of this study", 3),
            block("value-text", "paragraph", "New contribution."),
            block("implications", "heading", "Implications of all the available evidence", 3),
            block("implications-text", "paragraph", "Clinical implications."),
            block("intro", "heading", introduction, 2),
        ],
        segments=[],
    )
    preview = build_layout_preview(
        document,
        content_list_path=tmp_path / "content_list.json",
        preview_root=tmp_path / "preview",
    ).read_text(encoding="utf-8")

    for block_id in [
        "context", "evidence", "evidence-text", "value", "value-text",
        "implications", "implications-text", "intro",
    ]:
        assert f'id="{block_id}"' in preview
    for block_id in ["title", "article-info", "summary", "summary-text"]:
        assert f'id="{block_id}"' not in preview
    assert preview.count("Summary text.") == 1


@pytest.mark.parametrize("introduction", ["Introduction", "1. Introduction"])
def test_preview_preserves_content_before_introduction_without_an_extra_section(
    tmp_path: Path, introduction: str
) -> None:
    from PIL import Image

    Image.new("RGB", (20, 20), "white").save(tmp_path / "figure.png")
    document = Document(
        job_id="opening-content",
        metadata=PaperMetadata(title="Opening figure paper", abstract="Summary text."),
        source=SourceReference(
            library_prefix="users/0", item_key="ABCD2345", item_version=1,
            attachment_key="EFGH6789", attachment_version=1,
            original_path="paper.pdf", sha256="a" * 64,
        ),
        blocks=[
            DocumentBlock(id="authors", kind="paragraph", page=0, source="Author names."),
            DocumentBlock(id="duplicate", kind="paragraph", page=0, source="Summary text."),
            DocumentBlock(
                id="opening-figure", kind="figure", page=0, asset="figure.png",
                caption_source="Figure 1: Method overview.",
            ),
            DocumentBlock(
                id="opening-table", kind="table", page=0,
                source="<table><tr><td>Result</td></tr></table>",
            ),
            DocumentBlock(id="opening-equation", kind="equation", page=0, source="x = 1"),
            DocumentBlock(id="opening-algorithm", kind="algorithm", page=0, source="Return x"),
            DocumentBlock(id="intro", kind="heading", page=0, source=introduction, level=2),
        ],
        segments=[],
    )
    preview = build_layout_preview(
        document, content_list_path=tmp_path / "content_list.json",
        preview_root=tmp_path / "preview",
    ).read_text(encoding="utf-8")
    for block_id in [
        "opening-figure", "opening-table", "opening-equation", "opening-algorithm", "intro"
    ]:
        assert f'id="{block_id}"' in preview
    for block_id in ["authors", "duplicate"]:
        assert f'id="{block_id}"' not in preview
    assert preview.count("Summary text.") == 1
