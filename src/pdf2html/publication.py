from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict
from uuid import uuid4

from filelock import FileLock
from pydantic import BaseModel, ConfigDict

from .bundle import PaperBundle
from .bundle_verify import BundleVerificationError, verify_bundle
from .headings import is_front_matter_duplicate
from .models import SourceReference
from .shelf import (
    PAPER_ID_PATTERN,
    ShelfMetadata,
    read_shelf_metadata,
    record_added_at,
    shelf_metadata_path,
)
from .util import atomic_write_json, read_json, utc_now


class PublicationReport(TypedDict):
    paper_id: str
    status: Literal["published", "already_published", "review_required", "stale_revision"]
    old_revision: str | None
    new_revision: str
    removed_anchors: list[str]
    changed_anchors: list[str]
    backup_path: str | None


class PublicationError(RuntimeError):
    def __init__(self, message: str, report: PublicationReport | None = None) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True)
class PublicationResult:
    bundle_path: Path
    report: PublicationReport


class _PublicationJournal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    paper_id: str
    old_revision: str | None
    new_shelf: ShelfMetadata | None


def _check_directory(path: Path) -> None:
    if path.is_symlink() or path.is_junction() or (path.exists() and not path.is_dir()):
        raise PublicationError(f"发布路径必须为普通目录（{path}）。")


def _verified_bundle(bundle_path: Path) -> PaperBundle:
    _check_directory(bundle_path.parent)
    _check_directory(bundle_path.parent / "media")
    if bundle_path.is_symlink():
        raise PublicationError(f"归档清单不能是符号链接（{bundle_path}）。")
    try:
        bundle = PaperBundle.model_validate(read_json(bundle_path))
        if not PAPER_ID_PATTERN.fullmatch(bundle.paper_id):
            raise PublicationError(f"论文 ID 无效（{bundle.paper_id}）。")
        verified = verify_bundle(bundle_path)
    except (BundleVerificationError, KeyError, OSError, ValueError) as exc:
        raise PublicationError(f"归档校验失败（{bundle_path}）。{exc}") from exc
    if verified["bundle_revision"] != bundle.bundle_revision:
        raise PublicationError(f"归档在校验期间发生变化（{bundle_path}）。")
    return bundle


def find_existing_archive(source: SourceReference, library_root: Path) -> Path | None:
    papers_root = (library_root / "papers").resolve()
    key = source.item_key.lower()
    existing: list[Path] = []
    for path in papers_root.glob("*/paper.json"):
        if not path.parent.name.endswith(f"-{key}") or path.resolve() != path:
            continue
        try:
            document = read_json(path).get("document", {})
            reference = SourceReference.model_validate(document.get("source"))
        except (AttributeError, OSError, ValueError):
            continue
        if reference.library_prefix == source.library_prefix and reference.item_key.lower() == key:
            existing.append(path)
    if len(existing) > 1:
        raise ValueError("同一个 Zotero 条目对应多份正式归档，请先核对归档位置。")
    return existing[0] if existing else None


def _anchor_contents(bundle: PaperBundle) -> dict[str, tuple[object, ...]]:
    translations = {entry.id: entry.target for entry in bundle.translations}
    media = {entry.asset: entry.sha256 for entry in bundle.media}
    contents: dict[str, tuple[object, ...]] = {}
    abstract = bundle.document.metadata.abstract
    if abstract:
        contents["abstract"] = (abstract, translations.get("meta.abstract"))
    for block in bundle.document.blocks:
        if is_front_matter_duplicate(block):
            continue
        contents[f"block-{block.id}"] = (
            block.kind,
            block.level,
            block.page,
            block.source,
            translations.get(block.segment_id),
            block.caption_source,
            translations.get(block.caption_segment_id),
            block.footnote_source,
            translations.get(block.footnote_segment_id),
            media.get(block.asset),
            block.layout,
            tuple((member.label, media.get(member.asset)) for member in block.members),
        )
    return contents


def _report(old: PaperBundle | None, new: PaperBundle) -> PublicationReport:
    previous = _anchor_contents(old) if old is not None else {}
    current = _anchor_contents(new)
    return PublicationReport(
        paper_id=new.paper_id,
        status="published",
        old_revision=old.bundle_revision if old is not None else None,
        new_revision=new.bundle_revision,
        removed_anchors=sorted(previous.keys() - current.keys()),
        changed_anchors=sorted(
            anchor for anchor in previous.keys() & current.keys()
            if previous[anchor] != current[anchor]
        ),
        backup_path=None,
    )


def _stage_bundle(candidate_path: Path, bundle: PaperBundle, staged: Path) -> None:
    staged.mkdir(parents=True)
    (staged / "media").mkdir()
    members = {"paper.json", *(item.path for item in bundle.artifacts)}
    members.update(item.path for item in bundle.media)
    for member in sorted(members):
        shutil.copyfile(candidate_path.parent / member, staged / member)
    if _verified_bundle(staged / "paper.json").bundle_revision != bundle.bundle_revision:
        raise PublicationError("候选归档在暂存期间发生变化。")


def _recover_pending(library_root: Path, pending: Path) -> None:
    _check_directory(pending)
    if not pending.is_dir():
        return
    journal_path = pending / "journal.json"
    if journal_path.is_symlink():
        raise PublicationError(f"发布事务记录不能是符号链接（{journal_path}）。")
    if journal_path.exists():
        journal = _PublicationJournal.model_validate(read_json(journal_path))
        paper_id = journal.paper_id
        if not PAPER_ID_PATTERN.fullmatch(paper_id):
            raise PublicationError(f"发布事务的论文 ID 无效（{paper_id}）。")
        paper_dir = library_root / "papers" / paper_id
        staged = pending / "stage" / paper_id
        backup = pending / "previous" / paper_id
        for directory in (paper_dir, staged.parent, staged, backup.parent, backup):
            _check_directory(directory)
        if backup.exists() or journal.old_revision is None:
            if paper_dir.exists():
                if staged.exists():
                    raise PublicationError(f"无法根据事务记录恢复归档（{paper_dir}）。")
                paper_dir.rename(staged)
            if backup.exists():
                backup.rename(paper_dir)
        elif not paper_dir.exists():
            raise PublicationError(f"缺少待恢复的原归档（{paper_dir}）。")
        if (
            journal.new_shelf is not None
            and read_shelf_metadata(library_root, paper_id) == journal.new_shelf
        ):
            shelf_metadata_path(library_root, paper_id).unlink()
    shutil.rmtree(pending)


def _publish(
    candidate_path: Path,
    library_root: Path,
    state_root: Path,
    expected_revision: str | None,
) -> PublicationResult:
    pending = state_root / "pending"
    _recover_pending(library_root, pending)
    bundle = _verified_bundle(candidate_path)
    paper_id = bundle.paper_id
    paper_dir = library_root / "papers" / paper_id
    _check_directory(paper_dir)
    bundle_path = paper_dir / "paper.json"
    existing = find_existing_archive(bundle.document.source, library_root)
    if existing is not None and existing != bundle_path:
        raise PublicationError(
            f"同一 Zotero 条目已归档为 {existing.parent.name}，请重新运行 build 沿用该论文 ID。"
        )
    old = _verified_bundle(bundle_path) if paper_dir.exists() else None
    report = _report(old, bundle)
    if old is not None:
        old_source = old.document.source
        new_source = bundle.document.source
        if (old_source.library_prefix, old_source.item_key.upper()) != (
            new_source.library_prefix, new_source.item_key.upper()
        ):
            raise PublicationError("候选归档与现有归档属于不同的 Zotero 条目。")
        if old.bundle_revision == bundle.bundle_revision:
            report["status"] = "already_published"
            return PublicationResult(bundle_path, report)
        if expected_revision is None:
            report["status"] = "review_required"
            raise PublicationError("请核对归档修订和锚点后指定 --replace-revision。", report)
    if expected_revision != report["old_revision"]:
        report["status"] = "stale_revision"
        raise PublicationError("现有归档修订已变化，请重新核对。", report)

    staged = pending / "stage" / paper_id
    backup = pending / "previous" / paper_id
    history = state_root / "backups"
    _check_directory(history)
    history.mkdir(exist_ok=True)
    committed = history / uuid4().hex
    shelf = read_shelf_metadata(library_root, paper_id)
    new_shelf = (
        ShelfMetadata(paper_id=paper_id, added_at=utc_now(), source="built")
        if old is None and shelf is None else None
    )
    try:
        _stage_bundle(candidate_path, bundle, staged)
        journal = _PublicationJournal(
            paper_id=paper_id, old_revision=report["old_revision"], new_shelf=new_shelf
        )
        atomic_write_json(pending / "journal.json", journal.model_dump(mode="json"))
        paper_dir.parent.mkdir(exist_ok=True)
        if old is not None:
            backup.parent.mkdir()
            paper_dir.rename(backup)
        staged.rename(paper_dir)
        if new_shelf is not None:
            record_added_at(library_root, paper_id, added_at=new_shelf.added_at)
        pending.rename(committed)
    except BaseException:
        _recover_pending(library_root, pending)
        raise

    if old is None:
        shutil.rmtree(committed, ignore_errors=True)
    else:
        report["backup_path"] = str(committed / "previous" / paper_id / "paper.json")
    return PublicationResult(bundle_path, report)


def publish_candidate(
    candidate_path: Path,
    *,
    library_root: Path,
    expected_revision: str | None = None,
) -> PublicationResult:
    """核验并发布单份论文，在同一知识库内暂存和保留旧版。"""
    library_root = library_root.resolve()
    state_root = library_root / ".work" / "publication"
    try:
        for directory in (
            library_root, library_root / "papers", state_root.parent, state_root
        ):
            _check_directory(directory)
        state_root.mkdir(parents=True, exist_ok=True)
        lock = state_root / "publication.lock"
        if lock.is_symlink():
            raise PublicationError(f"发布锁不能是符号链接（{lock}）。")
        with FileLock(lock):
            return _publish(candidate_path, library_root, state_root, expected_revision)
    except (OSError, ValueError) as exc:
        raise PublicationError(f"归档发布失败。{exc}") from exc
