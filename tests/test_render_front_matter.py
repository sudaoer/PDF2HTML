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


@pytest.mark.parametrize(
    ("marker", "matches"),
    [("heading", True), ("heading", False), ("paragraph", True),
     ("paragraph", False), ("none", False)],
)
def test_preview_only_deduplicates_a_matching_explicit_pdf_abstract(
    tmp_path: Path, marker: str, matches: bool
) -> None:
    paragraphs = [
        "Pseudo-labels are confident predictions made on unlabeled target data by a "
        "classifier trained on labeled source data.",
        "Our key insight is that pseudo-labels are naturally imbalanced due to intrinsic "
        "data similarity, even when a model is trained on balanced source data and "
        "evaluated on balanced target data.",
        "Validated by extensive experimentation, our simple debiased learning delivers "
        "significant accuracy gains over the state-of-the-art on ImageNet-1K: 26% for "
        "semi-supervised learning with 0.2% annotations and 9% for zero-shot learning.",
    ]
    metadata_abstract = (
        "<p>" + " &nbsp; ".join(text.upper() for text in paragraphs).replace("-", " ") + "</p>"
        if matches else
        "We propose DebiasMatch. DebiasMatch significantly outperforms previous "
        "state-of-the-arts by more than 26% and 10.5% on semi-supervised learning "
        "and zero-shot learning tasks respectively."
    )
    blocks = [DocumentBlock(id="authors", kind="paragraph", page=0, source="Author names.")]
    if marker == "heading":
        blocks.append(DocumentBlock(
            id="pdf-abstract", kind="heading", page=0, source="Abstract", level=2,
            extra={"front_matter_role": "abstract_heading"},
        ))
    blocks.extend(
        DocumentBlock(
            id=f"b000{index + 4}", kind="paragraph", page=0,
            source=("Abstract: " if marker == "paragraph" and index == 0 else "") + text,
        ) for index, text in enumerate(paragraphs)
    )
    blocks.append(DocumentBlock(
        id="intro", kind="heading", page=0, source="1. Introduction", level=2,
    ))
    document = Document(
        job_id="abstract-versions",
        metadata=PaperMetadata(title="Debiased Learning", abstract=metadata_abstract),
        source=SourceReference(
            library_prefix="users/0", item_key="ABCD2345", item_version=1,
            attachment_key="EFGH6789", attachment_version=1,
            original_path="paper.pdf", sha256="a" * 64,
        ),
        blocks=blocks, segments=[],
    )
    preview = build_layout_preview(
        document, content_list_path=tmp_path / "content_list.json",
        preview_root=tmp_path / "preview",
    ).read_text(encoding="utf-8")
    retained = not matches and marker != "none"
    for block_id in ["b0004", "b0005", "b0006"]:
        assert (f'id="{block_id}"' in preview) == retained
    if marker == "heading":
        assert ('id="pdf-abstract"' in preview) == retained
    assert 'id="authors"' not in preview
    assert 'id="intro"' in preview
