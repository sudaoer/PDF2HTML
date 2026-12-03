from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_pipeline import prepared_document

from pdf2html.bundle import BundleBuildResult, build_bundle
from pdf2html.bundle_verify import verify_bundle
from pdf2html.publication import PublicationError, PublicationResult, publish_candidate
from pdf2html.shelf import read_shelf_metadata, shelf_metadata_path
from pdf2html.util import read_json


def _candidate(
    root: Path,
    *,
    paper_id: str | None = None,
    item_key: str | None = None,
    library_prefix: str = "users/0",
    revise: bool = False,
    prefix: str = "译文",
) -> BundleBuildResult:
    document, content_path = prepared_document(root / "parse")
    if item_key:
        document.source.item_key = item_key
    document.source.library_prefix = library_prefix
    if revise:
        document.blocks = [block for block in document.blocks if block.kind != "reference"]
    translations = {
        segment.id: (
            f"{prefix}：{segment.source}" if revise or segment.id == "meta.title"
            else f"译文：{segment.source}"
        )
        for segment in document.segments
    }
    return build_bundle(
        document,
        translations,
        content_list_path=content_path,
        library_root=root / "candidate",
        paper_id=paper_id,
    )


def test_replacement_requires_review_and_preserves_old_bundle_and_shelf(tmp_path: Path) -> None:
    library = tmp_path / "library"
    original = _candidate(tmp_path / "original", paper_id="established-id-abcd2345")
    first = publish_candidate(original.bundle_path, library_root=library)
    assert first.bundle_path == library / "papers" / original.paper_id / "paper.json"
    metadata_path = shelf_metadata_path(library, original.paper_id)
    metadata = metadata_path.read_bytes()
    old_manifest = first.bundle_path.read_bytes()

    candidate = _candidate(
        tmp_path / "updated", paper_id=original.paper_id, revise=True, prefix="新译文"
    )
    old = read_json(original.bundle_path)["document"]
    reference_id = next(block["id"] for block in old["blocks"] if block["kind"] == "reference")
    paragraph_id = next(block["id"] for block in old["blocks"] if block["kind"] == "paragraph")
    with pytest.raises(PublicationError) as recorded:
        publish_candidate(candidate.bundle_path, library_root=library)
    report = recorded.value.report
    assert report is not None
    assert report["status"] == "review_required"
    assert report["old_revision"] == original.revision
    assert report["new_revision"] == candidate.revision
    assert f"block-{reference_id}" in report["removed_anchors"]
    assert f"block-{paragraph_id}" in report["changed_anchors"]
    assert first.bundle_path.read_bytes() == old_manifest

    with pytest.raises(PublicationError) as stale:
        publish_candidate(
            candidate.bundle_path, library_root=library, expected_revision="sha256:" + "b" * 64
        )
    assert stale.value.report is not None
    assert stale.value.report["status"] == "stale_revision"
    assert first.bundle_path.read_bytes() == old_manifest

    result = publish_candidate(
        candidate.bundle_path, library_root=library, expected_revision=original.revision
    )
    assert result.report["status"] == "published"
    assert result.bundle_path.read_bytes() == candidate.bundle_path.read_bytes()
    assert metadata_path.read_bytes() == metadata
    backup_location = result.report["backup_path"]
    assert backup_location is not None
    backup = Path(backup_location)
    assert backup.is_relative_to(library / ".work")
    assert backup.read_bytes() == old_manifest
    assert verify_bundle(backup)["bundle_revision"] == original.revision
    assert verify_bundle(result.bundle_path)["bundle_revision"] == candidate.revision
    repeat = publish_candidate(
        candidate.bundle_path, library_root=library, expected_revision=original.revision
    )
    assert repeat.report["status"] == "already_published"
    assert list((library / ".work" / "publication" / "backups").iterdir()) == [
        backup.parents[2]
    ]


def test_rejects_corrupt_candidate_and_mismatched_zotero_item(tmp_path: Path) -> None:
    library = tmp_path / "library"
    original = _candidate(tmp_path / "original")
    initial = publish_candidate(original.bundle_path, library_root=library)
    expected_bytes = initial.bundle_path.read_bytes()
    candidate = _candidate(
        tmp_path / "different", paper_id=original.paper_id, item_key="DCBA4321"
    )
    with pytest.raises(PublicationError, match="不同的 Zotero 条目"):
        publish_candidate(
            candidate.bundle_path, library_root=library, expected_revision=original.revision
        )
    (candidate.paper_dir / "paper.zh-CN.md").write_text("文件已损坏", encoding="utf-8")
    with pytest.raises(PublicationError, match="归档校验失败"):
        publish_candidate(
            candidate.bundle_path, library_root=library, expected_revision=original.revision
        )
    assert initial.bundle_path.read_bytes() == expected_bytes


def test_replacement_failure_restores_archive_and_next_attempt_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "library"
    original = _candidate(tmp_path / "original")
    candidate = _candidate(tmp_path / "updated", prefix="新标题")
    first = publish_candidate(original.bundle_path, library_root=library)
    control = library / ".work" / "publication"
    pending = control / "pending"
    shelf_path = shelf_metadata_path(library, original.paper_id)
    original_shelf = shelf_path.read_bytes()
    rename = Path.rename

    def fail_commit(path: Path, target: Path) -> Path:
        if path == pending:
            raise OSError("模拟提交目录失败")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_commit)
        with pytest.raises(PublicationError, match="模拟提交目录失败"):
            publish_candidate(
                candidate.bundle_path, library_root=library, expected_revision=original.revision
            )
    assert verify_bundle(first.bundle_path)["bundle_revision"] == original.revision
    assert not pending.exists()
    assert shelf_path.read_bytes() == original_shelf

    # 在新归档到位之后、事务提交之前模拟进程终止留下的磁盘状态。
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_commit)
        from pdf2html import publication

        recover = publication._recover_pending

        def cannot_recover(root: Path, journal: Path) -> None:
            if (journal / "journal.json").exists():
                raise OSError("模拟进程终止")
            recover(root, journal)

        patch.setattr(publication, "_recover_pending", cannot_recover)
        with pytest.raises(PublicationError, match="模拟进程终止"):
            publish_candidate(
                candidate.bundle_path, library_root=library, expected_revision=original.revision
            )
    assert verify_bundle(first.bundle_path)["bundle_revision"] == candidate.revision
    assert (pending / "previous" / original.paper_id / "paper.json").is_file()
    with pytest.raises(PublicationError, match="请核对归档修订"):
        publish_candidate(candidate.bundle_path, library_root=library)
    assert verify_bundle(first.bundle_path)["bundle_revision"] == original.revision
    assert shelf_path.read_bytes() == original_shelf
    assert not pending.exists()


def test_new_publication_rolls_back_shelf_and_archive_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf2html import publication

    library = tmp_path / "library"
    candidate = _candidate(tmp_path / "candidate")
    record_added_at = publication.record_added_at

    def fail_after_shelf(root: Path, paper_id: str, *, added_at: str | None = None) -> None:
        record_added_at(root, paper_id, added_at=added_at)
        raise OSError("模拟记录书架后中断")

    with monkeypatch.context() as patch:
        patch.setattr(publication, "record_added_at", fail_after_shelf)
        with pytest.raises(PublicationError, match="模拟记录书架后中断"):
            publish_candidate(candidate.bundle_path, library_root=library)
    assert not (library / "papers" / candidate.paper_id).exists()
    assert read_shelf_metadata(library, candidate.paper_id) is None
    result = publish_candidate(candidate.bundle_path, library_root=library)
    assert verify_bundle(result.bundle_path)["bundle_revision"] == candidate.revision
    assert read_shelf_metadata(library, candidate.paper_id) is not None


def test_concurrent_publication_checks_revision_and_preserves_shelf_entries(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library"
    original = _candidate(tmp_path / "original")
    other = _candidate(tmp_path / "other", item_key="DCBA4321")
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(publish_candidate, original.bundle_path, library_root=library)
        second = executor.submit(publish_candidate, other.bundle_path, library_root=library)
        first.result()
        second.result()
    assert read_shelf_metadata(library, original.paper_id) is not None
    assert read_shelf_metadata(library, other.paper_id) is not None

    updated = [
        _candidate(tmp_path / "one", prefix="第一版"),
        _candidate(tmp_path / "two", prefix="第二版"),
    ]

    def attempt(candidate: BundleBuildResult) -> PublicationResult | PublicationError:
        try:
            return publish_candidate(
                candidate.bundle_path, library_root=library, expected_revision=original.revision
            )
        except PublicationError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, updated))
    errors = [result for result in results if isinstance(result, PublicationError)]
    completed = [result for result in results if isinstance(result, PublicationResult)]
    assert len(errors) == len(completed) == 1
    assert errors[0].report is not None
    assert errors[0].report["status"] == "stale_revision"
    assert errors[0].report["old_revision"] == completed[0].report["new_revision"]
    assert verify_bundle(completed[0].bundle_path)["bundle_revision"] in {
        item.revision for item in updated
    }


def test_first_publication_deduplicates_candidates_after_title_change(tmp_path: Path) -> None:
    library = tmp_path / "library"
    original = _candidate(tmp_path / "old-title")
    renamed = _candidate(
        tmp_path / "new-title", paper_id="renamed-routing-networks-abcd2345", prefix="新标题"
    )

    def attempt(bundle: BundleBuildResult) -> PublicationResult | PublicationError:
        try:
            return publish_candidate(bundle.bundle_path, library_root=library)
        except PublicationError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, (original, renamed)))

    errors = [result for result in results if isinstance(result, PublicationError)]
    completed = [result for result in results if isinstance(result, PublicationResult)]
    assert len(errors) == len(completed) == 1
    winner = completed[0]
    assert winner.report["paper_id"] in str(errors[0])
    assert "重新运行 build" in str(errors[0])
    assert list((library / "papers").iterdir()) == [winner.bundle_path.parent]
    assert verify_bundle(winner.bundle_path)["bundle_revision"] == winner.report["new_revision"]

    group_candidate = _candidate(
        tmp_path / "group", paper_id="group-routing-networks-abcd2345", library_prefix="groups/42"
    )
    assert publish_candidate(group_candidate.bundle_path, library_root=library).report[
        "status"
    ] == "published"
