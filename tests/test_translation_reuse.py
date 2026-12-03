from pathlib import Path

import pytest

from pdf2html.bundle import build_bundle
from pdf2html.document import _protected_tokens, write_translation_tasks
from pdf2html.models import Document, DocumentBlock, PaperMetadata, Segment, SourceReference
from pdf2html.translations import (
    TranslationError,
    load_translations,
    reconcile_translation_artifacts,
)
from pdf2html.util import atomic_write_json, hash_text, read_json

PDF_FIXTURE = "%PDF-1.7\n"


def _document(job_id: str, **paragraphs: str) -> Document:
    title = "Study"
    blocks: list[DocumentBlock] = []
    segments = [Segment(id="meta.title", role="title", source=title, source_hash=hash_text(title))]
    for name, source in paragraphs.items():
        block_id = f"{job_id}-{name}"
        segment = Segment(
            id=f"{block_id}.text",
            role="paragraph",
            source=source,
            source_hash=hash_text(source),
            protected=_protected_tokens(source),
        )
        blocks.append(
            DocumentBlock(
                id=block_id, kind="paragraph", page=0, source=source, segment_id=segment.id
            )
        )
        segments.append(segment)
    return Document(
        job_id=job_id,
        metadata=PaperMetadata(title=title),
        source=SourceReference(
            library_prefix="users/0",
            item_key="ABCD2345",
            item_version=1,
            attachment_key="ABCDEFGH",
            attachment_version=1,
            original_path="source.pdf",
            sha256=hash_text(PDF_FIXTURE),
        ),
        blocks=blocks,
        segments=segments,
    )


def _build_archive(root: Path, document: Document, targets: dict[str, str]) -> Path:
    return build_bundle(
        document,
        targets,
        content_list_path=root / "content_list.json",
        library_root=root / "library",
    ).bundle_path


def _write_legacy_job(root: Path, document: Document, targets: dict[str, str]) -> Path:
    job = root / document.job_id
    write_translation_tasks(document, job / "translations", targets=targets)
    (job / "source.pdf").write_text(PDF_FIXTURE, encoding="utf-8", newline="\n")
    atomic_write_json(
        job / "manifest.json",
        {
            "job_id": document.job_id,
            "source": document.source.model_dump(mode="json"),
            "mineru": {"version": "3.4.5"},
        },
    )
    return job


def test_reuses_verified_archive_without_workspace(tmp_path: Path) -> None:
    old = _document("old", method="The result is shown in [1].")
    bundle = _build_archive(
        tmp_path, old, {"meta.title": "研究", "old-method.text": "结果见 [1]。"}
    )
    archived = bundle.read_bytes()
    new = _document("new", result="The result is shown in [1].")
    translation_dir = tmp_path / "translations"

    report = reconcile_translation_artifacts(
        new,
        task_dir=tmp_path / "tasks",
        translation_dir=translation_dir,
        history_dir=tmp_path / "history",
        archive_key="initial",
        report_path=tmp_path / "reuse.json",
        legacy_bundle_path=bundle,
        legacy_jobs_root=tmp_path / "missing-jobs",
    )

    assert report["reused_from"] == {"current": 0, "bundle": 2, "legacy_job": 0}
    assert report["pending"] == report["conflicts"] == 0
    assert load_translations(new, translation_dir)["new-result.text"] == "结果见 [1]。"
    assert bundle.read_bytes() == archived


def test_combines_legacy_sources_and_preserves_current_translation(tmp_path: Path) -> None:
    old = _document("old", same="Same.", conflict="Conflict.", current="Current.", edit="Old.")
    archived_targets = {
        "meta.title": "研究",
        "old-same.text": "一致。",
        "old-conflict.text": "归档译文。",
        "old-current.text": "旧归档译文。",
        "old-edit.text": "原文。",
    }
    bundle = _build_archive(tmp_path, old, archived_targets)
    legacy_root = tmp_path / "old-jobs"
    legacy_job = _write_legacy_job(
        legacy_root, old, {**archived_targets, "old-conflict.text": "旧工作译文。"}
    )
    new = _document("new", same="Same.", conflict="Conflict.", current="Current.", edit="New.")
    previous = tmp_path / "previous"
    [previous_part] = write_translation_tasks(
        new, previous, targets={"new-current.text": "人工更新的当前译文。"}
    )
    [legacy_part] = (legacy_job / "translations").glob("part-*.json")
    previous_bytes = previous_part.read_bytes()
    legacy_bytes = legacy_part.read_bytes()
    translation_dir = tmp_path / "translations"

    report = reconcile_translation_artifacts(
        new,
        task_dir=tmp_path / "tasks",
        translation_dir=translation_dir,
        history_dir=tmp_path / "history",
        archive_key="previous-layout",
        report_path=tmp_path / "reuse.json",
        previous_translation_dir=previous,
        legacy_bundle_path=bundle,
        legacy_jobs_root=legacy_root,
    )

    [part] = translation_dir.glob("part-*.json")
    entries = read_json(part)["translations"]
    assert {entry["id"]: entry["target"] for entry in entries} == {
        "meta.title": "研究",
        "new-same.text": "一致。",
        "new-conflict.text": None,
        "new-current.text": "人工更新的当前译文。",
        "new-edit.text": None,
    }
    assert report["reused_from"] == {"current": 1, "bundle": 2, "legacy_job": 0}
    assert report["pending"] == 2
    assert report["conflicts"] == 1
    assert (Path(report["archive"]) / previous_part.name).read_bytes() == previous_bytes
    assert previous_part.read_bytes() == previous_bytes
    assert legacy_part.read_bytes() == legacy_bytes


def test_skips_corruption_and_invalid_protected_tokens(tmp_path: Path) -> None:
    old = _document("old", stable="Stable.", protected="Text with [1] and [1].")
    archived_targets = {
        "meta.title": "研究", "old-stable.text": "最新译文。", "old-protected.text": "[1] 和 [1]。"
    }
    bundle = _build_archive(tmp_path, old, archived_targets)
    (bundle.parent / "paper.zh-CN.md").write_text("内容与归档校验不符。", encoding="utf-8")
    legacy_root = tmp_path / "old-jobs"
    legacy_job = _write_legacy_job(
        legacy_root, old, {**archived_targets, "old-protected.text": "只保留一次 [1]。"}
    )
    (legacy_job / "translations" / "part-invalid.json").write_text("{", encoding="utf-8")
    wrong_pdf = _document("wrong", stable="Stable.")
    wrong_pdf.source.sha256 = hash_text("Different PDF")
    _write_legacy_job(legacy_root, wrong_pdf, {"wrong-stable.text": "不同 PDF 的译文。"})
    new = _document("new", stable="Stable.", protected="Text with [1] and [1].")
    translation_dir = tmp_path / "translations"

    report = reconcile_translation_artifacts(
        new,
        task_dir=tmp_path / "tasks",
        translation_dir=translation_dir,
        history_dir=tmp_path / "history",
        archive_key="initial",
        report_path=tmp_path / "reuse.json",
        legacy_bundle_path=bundle,
        legacy_jobs_root=legacy_root,
    )

    [part] = translation_dir.glob("part-*.json")
    assert {e["id"]: e["target"] for e in read_json(part)["translations"]} == {
        "meta.title": "研究", "new-stable.text": "最新译文。", "new-protected.text": None
    }
    assert report["reused_from"] == {"current": 0, "bundle": 0, "legacy_job": 2}
    for message in ("旧归档校验", "翻译文件格式", "PDF 哈希失配", "出现次数失配"):
        assert any(message in warning for warning in report["warnings"])


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("role", "caption", "role changed"),
        ("target", "仅有 [1]。", "changed protected token counts"),
        ("target", "重复 [1] [1] [1]。", "changed protected token counts"),
    ],
)
def test_loading_requires_matching_role_and_protected_token_counts(
    tmp_path: Path, field: str, value: str, message: str,
) -> None:
    document = _document("new", body="Text with [1] and [1].")
    [part] = write_translation_tasks(
        document, tmp_path, targets={"meta.title": "研究", "new-body.text": "[1] 和 [1]。"}
    )
    payload = read_json(part)
    payload["translations"][1][field] = value
    atomic_write_json(part, payload)

    with pytest.raises(TranslationError, match=message):
        load_translations(document, tmp_path)
