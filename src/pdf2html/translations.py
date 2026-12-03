from __future__ import annotations

import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from .bundle import BundleError, PaperBundle
from .bundle_verify import BundleVerificationError, verify_bundle
from .document import write_translation_tasks
from .models import Document, Segment, TranslationEntry, TranslationFile
from .util import atomic_write_json, hash_file, hash_text, read_json


class TranslationError(RuntimeError):
    """Translation files are incomplete or inconsistent."""


def _completed_target(value: str | None) -> str:
    target = (value or "").strip()
    if not target or target.casefold() in {"todo", "tbd", "null"}:
        return ""
    return target


def _changed_tokens(segment: Segment, target: str) -> list[str]:
    return [
        token for token in segment.protected if target.count(token) != segment.source.count(token)
    ]


def _read_translation_file(path: Path, job_id: str) -> TranslationFile:
    payload = TranslationFile.model_validate(read_json(path))
    if payload.job_id != job_id:
        raise TranslationError(f"{path} belongs to job {payload.job_id}, not {job_id}.")
    if (payload.schema_version, payload.source_language, payload.target_language) != (
        1, "en", "zh-CN"
    ):
        raise TranslationError(f"Unsupported translation schema or language pair in {path}.")
    return payload


def load_translations(document: Document, translation_dir: Path) -> dict[str, str]:
    expected = {segment.id: segment for segment in document.segments}
    translations: dict[str, str] = {}
    paths = sorted(translation_dir.glob("part-*.json"))
    if not paths:
        raise TranslationError(f"No translation files found under {translation_dir}.")
    for path in paths:
        payload = _read_translation_file(path, document.job_id)
        for entry in payload.translations:
            source = expected.get(entry.id)
            if source is None:
                raise TranslationError(f"{path} contains unknown segment {entry.id}.")
            if entry.id in translations:
                raise TranslationError(f"Segment {entry.id} appears in more than one file.")
            if entry.role != source.role:
                raise TranslationError(f"Translation role changed for segment {entry.id}.")
            if entry.source_hash != source.source_hash or entry.source != source.source:
                raise TranslationError(
                    f"Source text changed for segment {entry.id}; retranslate it."
                )
            target = _completed_target(entry.target)
            if not target:
                raise TranslationError(f"Segment {entry.id} has no completed translation.")
            changed = _changed_tokens(source, target)
            if changed:
                reason = (
                    "lost protected tokens"
                    if any(token not in target for token in changed)
                    else "changed protected token counts"
                )
                raise TranslationError(
                    f"Segment {entry.id} {reason}: {changed[:3]}"
                )
            translations[entry.id] = target
    missing_ids = sorted(set(expected) - set(translations))
    if missing_ids:
        raise TranslationError(
            f"Missing {len(missing_ids)} translated segments, beginning with {missing_ids[:5]}."
        )
    return translations


type _TranslationKey = tuple[str, str, str]


def _translation_key(entry: Segment | TranslationEntry) -> _TranslationKey:
    return entry.role, entry.source_hash, entry.source


def _translation_paths(directory: Path, warnings: list[str]) -> list[Path]:
    if directory.is_symlink():
        warnings.append(f"翻译目录为符号链接，已跳过 {directory}")
        return []
    paths: list[Path] = []
    for path in sorted(directory.glob("part-*.json")):
        if path.is_file() and not path.is_symlink():
            paths.append(path)
        else:
            warnings.append(f"翻译文件不可读取，已跳过 {path}")
    return paths


def _read_reuse_entries(
    paths: list[Path], job_id: str, warnings: list[str]
) -> list[TranslationEntry]:
    entries: dict[str, TranslationEntry] = {}
    duplicate_ids: set[str] = set()
    for path in paths:
        try:
            payload = _read_translation_file(path, job_id)
        except (OSError, ValueError, TranslationError):
            warnings.append(f"翻译文件格式、语言或作业标识无效，已跳过 {path}")
            continue
        for entry in payload.translations:
            if entry.id in entries:
                duplicate_ids.add(entry.id)
            entries[entry.id] = entry

    accepted: list[TranslationEntry] = []
    for entry in entries.values():
        if entry.id in duplicate_ids or entry.source_hash != hash_text(entry.source):
            warnings.append(f"作业 {job_id} 的片段 {entry.id} 标识重复或原文哈希失配")
        else:
            accepted.append(entry)
    return accepted


def _read_bundle_entries(
    path: Path | None, document: Document, warnings: list[str]
) -> list[TranslationEntry]:
    if path is None:
        return []
    try:
        if not path.exists():
            return []
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Unsafe bundle path")
        bundle = PaperBundle.model_validate(read_json(path))
        current_source = document.source
        archived_source = bundle.document.source
        if (archived_source.library_prefix, archived_source.item_key, archived_source.sha256) != (
            current_source.library_prefix, current_source.item_key, current_source.sha256
        ):
            warnings.append(f"旧归档的 Zotero 来源或 PDF 哈希失配，已跳过 {path}")
            return []
        if bundle.document.schema_version != 2:
            raise ValueError("Unsupported document schema")
        report = verify_bundle(path)
        if report["bundle_revision"] != bundle.bundle_revision:
            raise ValueError("Bundle changed during validation")
    except (KeyError, OSError, ValueError, BundleError, BundleVerificationError):
        warnings.append(f"旧归档校验未通过，已跳过 {path}")
        return []

    entries: list[TranslationEntry] = []
    for segment, translation in zip(bundle.document.segments, bundle.translations, strict=True):
        if segment.source_hash != hash_text(segment.source):
            warnings.append(f"旧归档 {bundle.paper_id} 的片段 {segment.id} 原文哈希失配")
            continue
        entries.append(
            TranslationEntry(
                id=segment.id,
                role=segment.role,
                source_hash=segment.source_hash,
                source=segment.source,
                target=translation.target,
            )
        )
    return entries


def _read_legacy_job_entries(
    root: Path | None, document: Document, warnings: list[str]
) -> list[TranslationEntry]:
    if root is None:
        return []
    entries: list[TranslationEntry] = []
    source = document.source
    for path in sorted(root.glob("*/manifest.json")):
        job_dir = path.parent
        try:
            if path.is_symlink() or job_dir.is_symlink():
                raise ValueError("Unsafe manifest path")
            manifest = read_json(path)
            old_source = manifest["source"]
            if old_source["item_key"] != source.item_key:
                continue
            version = manifest["mineru"]["version"]
            if not isinstance(version, str) or not version.startswith("3."):
                continue
            if (old_source["library_prefix"], old_source["sha256"]) != (
                source.library_prefix, source.sha256
            ):
                warnings.append(f"旧作业 {job_dir.name} 的 Zotero 来源或 PDF 哈希失配")
                continue
            job_id = manifest["job_id"]
            if job_id != job_dir.name:
                raise ValueError("Invalid manifest job ID")
            pdf = job_dir / "source.pdf"
            if pdf.is_symlink() or (pdf.exists() and hash_file(pdf) != source.sha256):
                warnings.append(f"旧作业 {job_dir.name} 的 PDF 副本校验未通过")
                continue
        except (KeyError, OSError, TypeError, ValueError):
            warnings.append(f"旧作业记录无效，已跳过 {job_dir.name}")
            continue
        paths = _translation_paths(job_dir / "translations", warnings)
        entries.extend(_read_reuse_entries(paths, job_id, warnings))
    return entries


def _candidate_index(
    entries: list[TranslationEntry],
) -> dict[_TranslationKey, list[TranslationEntry]]:
    candidates: dict[_TranslationKey, list[TranslationEntry]] = defaultdict(list)
    for entry in entries:
        if _completed_target(entry.target):
            candidates[_translation_key(entry)].append(entry)
    return candidates


def _matching_targets(
    segment: Segment, entries: list[TranslationEntry], warnings: list[str]
) -> dict[str, set[str]]:
    targets: dict[str, set[str]] = defaultdict(set)
    for entry in entries:
        target = _completed_target(entry.target)
        if _changed_tokens(segment, target):
            warnings.append(f"旧译文片段 {entry.id} 的受保护内容出现次数失配")
        else:
            targets[target].add(entry.id)
    return targets


def reconcile_translation_artifacts(
    document: Document,
    *,
    task_dir: Path,
    translation_dir: Path,
    history_dir: Path,
    archive_key: str,
    report_path: Path,
    previous_translation_dir: Path | None = None,
    legacy_bundle_path: Path | None = None,
    legacy_jobs_root: Path | None = None,
) -> dict[str, Any]:
    warnings: list[str] = []
    existing_paths = _translation_paths(previous_translation_dir or translation_dir, warnings)
    existing = _read_reuse_entries(existing_paths, document.job_id, warnings)
    old_by_id = {entry.id: entry for entry in existing}
    current_candidates = _candidate_index(existing)
    bundle_candidates = _candidate_index(
        _read_bundle_entries(legacy_bundle_path, document, warnings)
    )
    job_candidates = _candidate_index(
        _read_legacy_job_entries(legacy_jobs_root, document, warnings)
    )

    archive = history_dir / archive_key / "translations"
    if existing_paths:
        archive.mkdir(parents=True, exist_ok=True)
        for path in existing_paths:
            destination = archive / path.name
            if not destination.exists():
                shutil.copy2(path, destination)

    reused_targets: dict[str, str] = {}
    reused_old_ids: set[str] = set()
    reused_from = {"current": 0, "bundle": 0, "legacy_job": 0}
    invalidated = 0
    conflicts = 0
    for segment in document.segments:
        key = _translation_key(segment)
        matches = _matching_targets(segment, current_candidates.get(key, []), warnings)
        old_entry = old_by_id.get(segment.id)
        origin = "current"
        if matches:
            old_target = _completed_target(old_entry.target) if old_entry else ""
            if segment.id in matches.get(old_target, set()):
                matches = {old_target: matches[old_target]}
        else:
            bundle_matches = _matching_targets(segment, bundle_candidates.get(key, []), warnings)
            job_matches = _matching_targets(segment, job_candidates.get(key, []), warnings)
            matches = bundle_matches | job_matches
            origin = "bundle" if bundle_matches else "legacy_job"
        if len(matches) == 1:
            target, ids = next(iter(matches.items()))
            if origin == "current":
                reused_old_ids.update(ids)
            reused_from[origin] += 1
            reused_targets[segment.id] = target
            continue
        if matches:
            conflicts += 1
        if old_entry is not None and _translation_key(old_entry) != key:
            invalidated += 1

    write_translation_tasks(document, task_dir, targets=reused_targets)
    write_translation_tasks(document, translation_dir, targets=reused_targets)
    report: dict[str, Any] = {
        "job_id": document.job_id,
        "segments": len(document.segments),
        "reused": len(reused_targets),
        "pending": len(document.segments) - len(reused_targets),
        "conflicts": conflicts,
        "reused_from": reused_from,
        "warnings": list(dict.fromkeys(warnings)),
        "invalidated": invalidated,
        "obsolete": len(set(old_by_id) - reused_old_ids),
        "archive": str(archive.resolve()) if existing_paths else "",
    }
    atomic_write_json(report_path, report)
    return report
