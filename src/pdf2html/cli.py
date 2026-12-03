from __future__ import annotations

import json
import re
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, TypedDict
from uuid import uuid4

import httpx
import typer
import uvicorn
from filelock import FileLock

from .bundle import BundleError, PaperBundle, build_bundle
from .config import resolve_library_root
from .document import build_document, write_document
from .layout import LayoutOverrideError, ensure_source_crop_media, load_layout_overrides
from .mineru_runner import (
    MinerUError,
    MinerURuntime,
    executable_path,
    mineru_version,
    prepare_runtime,
    run_mineru,
    verify_mineru_result,
)
from .models import (
    JOB_SCHEMA_VERSION,
    Document,
    Glossary,
    JobManifest,
    MinerURecord,
    PaperMetadata,
    SourceReference,
    migrate_job_manifest,
)
from .publication import PublicationError, find_existing_archive, publish_candidate
from .render import build_layout_preview
from .screenshot import ScreenshotError, render_pdf_page, render_webpage
from .server import ServerError, create_app, verify_http_app
from .text_corrections import TextCorrectionError, load_text_corrections
from .translations import (
    TranslationError,
    load_translations,
    reconcile_translation_artifacts,
)
from .util import (
    atomic_write_json,
    hash_file,
    hash_text,
    read_json,
    relative_to,
    slugify,
    utc_now,
)
from .verify import BundleVerificationError, structure_report, verify_bundle, write_structure_report
from .zotero import Library, SelectedPaper, ZoteroClient, ZoteroError

app = typer.Typer(
    name="pdf2html",
    help="将 Zotero 中的 PDF 转换为离线双语论文库。",
    no_args_is_help=True,
)

LAYOUT_PIPELINE_VERSION = "11"


class ParseTier(StrEnum):
    FLASH = "flash"
    BASIC = "basic"
    STANDARD = "standard"
    ADVANCED = "advanced"


@dataclass(frozen=True)
class LayoutInputs:
    content_path: Path
    content_sha256: str
    middle_path: Path
    middle_sha256: str
    override_path: Path
    override_sha256: str
    correction_path: Path
    correction_sha256: str
    fingerprint: str


class LayoutDocumentArgs(TypedDict):
    job_id: str
    metadata: PaperMetadata
    source: SourceReference
    content_list_path: Path
    middle_json_path: Path
    content_sha256: str
    source_pdf: Path


def _root() -> Path:
    return Path.cwd().resolve()


def _job_dir(job_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", job_id):
        raise typer.BadParameter(f"无效的任务 ID {job_id!r}")
    jobs_root = (_root() / ".work" / "jobs").resolve()
    path = jobs_root / job_id
    if path.is_symlink():
        raise typer.BadParameter(f"任务目录不能是符号链接 {path}")
    return path


def _manifest_path(job_id: str) -> Path:
    return _job_dir(job_id) / "manifest.json"


def _load_manifest(job_id: str) -> JobManifest:
    path = _manifest_path(job_id)
    if not path.is_file():
        raise typer.BadParameter(f"找不到任务 {job_id}")
    manifest = JobManifest.model_validate(migrate_job_manifest(read_json(path)))
    if manifest.job_id != job_id:
        raise ValueError(f"任务记录的 ID 与目录不一致 {path}")
    return manifest


def _save_manifest(manifest: JobManifest) -> None:
    manifest.updated_at = utc_now()
    atomic_write_json(_manifest_path(manifest.job_id), manifest.model_dump(mode="json"))


@contextmanager
def _locked_job(job_id: str) -> Iterator[JobManifest]:
    job_dir = _job_dir(job_id)
    if not job_dir.is_dir():
        raise typer.BadParameter(f"找不到任务 {job_id}")
    with FileLock(job_dir / ".lock"):
        manifest = _load_manifest(job_id)
        if manifest.schema_version != JOB_SCHEMA_VERSION:
            raise ValueError("旧任务可用于读取归档和复用译文。请用 prepare 创建新版任务。")
        yield manifest


@contextmanager
def _stage_generation(parent: Path) -> Iterator[tuple[Path, Path]]:
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / uuid4().hex
    with TemporaryDirectory(dir=parent, prefix=".staging-") as temporary:
        stage = Path(temporary) / "result"
        stage.mkdir()
        yield stage, destination
        stage.rename(destination)


def _verify_job_parse(manifest: JobManifest) -> None:
    job_dir = _job_dir(manifest.job_id)
    result = verify_mineru_result(
        job_dir / "mineru",
        source_sha256=manifest.source.sha256,
        parse_key=manifest.mineru.parse_key,
        result_sha256=manifest.mineru.result_sha256,
    )
    if (
        result.version != manifest.mineru.version
        or result.tier != manifest.mineru.tier
        or result.content_list_path.resolve() != (_root() / manifest.mineru.content_list_path)
        or result.middle_json_path.resolve() != (_root() / manifest.mineru.middle_json_path)
    ):
        raise ValueError("任务记录与 MinerU 解析结果不一致。请重新运行 prepare。")


def _layout_inputs(manifest: JobManifest) -> LayoutInputs:
    job_dir = _job_dir(manifest.job_id)
    source_copy = job_dir / "source.pdf"
    if not source_copy.is_file() or hash_file(source_copy) != manifest.source.sha256:
        raise ValueError("任务的源 PDF 缺失或 SHA-256 已变化。")
    _verify_job_parse(manifest)
    content_path = _root() / manifest.mineru.content_list_path
    content_hash = hash_file(content_path)
    middle_path = _root() / manifest.mineru.middle_json_path
    middle_hash = hash_file(middle_path)
    override_path = job_dir / "layout_overrides.json"
    override_hash = hash_file(override_path) if override_path.is_file() else ""
    correction_path = job_dir / "text_corrections.json"
    correction_hash = hash_file(correction_path) if correction_path.is_file() else ""
    fingerprint = hash_text(
        ":".join(
            (
                LAYOUT_PIPELINE_VERSION,
                hash_text(manifest.source.model_dump_json()),
                hash_text(manifest.metadata.model_dump_json()),
                manifest.mineru.parse_key,
                manifest.mineru.result_sha256,
                content_hash,
                middle_hash,
                override_hash,
                correction_hash,
            )
        )
    )
    return LayoutInputs(
        content_path,
        content_hash,
        middle_path,
        middle_hash,
        override_path,
        override_hash,
        correction_path,
        correction_hash,
        fingerprint,
    )


def _write_layout(manifest: JobManifest, inputs: LayoutInputs | None = None) -> dict[str, Any]:
    inputs = inputs or _layout_inputs(manifest)
    job_dir = _job_dir(manifest.job_id)
    override_errors: list[str] = []
    document_args: LayoutDocumentArgs = {
        "job_id": manifest.job_id,
        "metadata": manifest.metadata,
        "source": manifest.source,
        "content_list_path": inputs.content_path,
        "middle_json_path": inputs.middle_path,
        "content_sha256": inputs.content_sha256,
        "source_pdf": job_dir / "source.pdf",
    }
    try:
        overrides = load_layout_overrides(
            inputs.override_path,
            job_id=manifest.job_id,
            source_sha256=manifest.source.sha256,
            content_sha256=inputs.content_sha256,
        )
        corrections = load_text_corrections(
            inputs.correction_path,
            job_id=manifest.job_id,
            source_sha256=manifest.source.sha256,
            content_sha256=inputs.content_sha256,
        )
        document = build_document(
            **document_args, overrides=overrides, text_corrections=corrections,
        )
    except (LayoutOverrideError, TextCorrectionError) as exc:
        override_errors.append(str(exc))
        document = build_document(**document_args)
    document.layout_info.update(
        {
            "pipeline_version": LAYOUT_PIPELINE_VERSION,
            "layout_input_hash": inputs.fingerprint,
            "overrides_sha256": inputs.override_sha256,
            "text_corrections_sha256": inputs.correction_sha256,
            "middle_sha256": inputs.middle_sha256,
        }
    )
    with _stage_generation(job_dir / "layouts") as (stage, destination):
        write_document(document, stage / "layout_document.json")
        preview = build_layout_preview(
            document,
            content_list_path=inputs.content_path,
            preview_root=stage / "layout_preview",
        )
        report = write_structure_report(
            document,
            stage / "layout_report.json",
            extra_errors=override_errors,
        )
        layout_hash = hash_file(stage / "layout_document.json")
        report_hash = hash_file(stage / "layout_report.json")
        preview_relative = preview.relative_to(stage)
    manifest.layout_document_path = relative_to(destination / "layout_document.json", _root())
    manifest.layout_preview_path = relative_to(destination / preview_relative, _root())
    manifest.layout_report_path = relative_to(destination / "layout_report.json", _root())
    manifest.layout_overrides_path = relative_to(inputs.override_path, _root())
    manifest.layout_input_hash = inputs.fingerprint
    manifest.layout_document_hash = layout_hash
    manifest.layout_report_hash = report_hash
    manifest.translation_task_dir = ""
    _clear_candidate(manifest)
    manifest.status = (
        "awaiting_layout_review" if report["status"] == "passed" else "layout_review_required"
    )
    manifest.error = "; ".join(report["errors"])
    manifest.warnings = list(report["warnings"])
    _save_manifest(manifest)
    return report


def _assert_current_layout(manifest: JobManifest) -> tuple[Document, dict[str, Any]]:
    if _layout_inputs(manifest).fingerprint != manifest.layout_input_hash:
        raise ValueError(
            "Layout inputs changed; run the layout command and review the preview again."
        )
    layout_path = _root() / manifest.layout_document_path
    report_path = _root() / manifest.layout_report_path
    if not layout_path.is_file() or not report_path.is_file():
        raise ValueError("Layout artifacts are missing; run the layout command first.")
    if hash_file(layout_path) != manifest.layout_document_hash:
        raise ValueError("The reviewed layout document changed; run layout again.")
    if hash_file(report_path) != manifest.layout_report_hash:
        raise ValueError("版面报告已变化，请重新运行 layout。")
    report_raw = read_json(report_path)
    if not isinstance(report_raw, dict) or report_raw.get("status") != "passed":
        raise ValueError("Layout validation has not passed.")
    document = Document.model_validate(read_json(layout_path))
    current_report = structure_report(document)
    if current_report["status"] != "passed":
        raise ValueError("The reviewed layout document no longer passes structural validation.")
    return document, current_report


def _clear_candidate(manifest: JobManifest) -> None:
    manifest.bundle_path = ""
    manifest.bundle_revision = ""
    manifest.verification_report_path = ""


def _load_finalized_document(manifest: JobManifest) -> Document:
    if not manifest.document_path or not manifest.layout_document_hash:
        raise ValueError("The job has no finalized layout document.")
    document_path = _root() / manifest.document_path
    if not document_path.is_file():
        raise ValueError(f"The finalized layout document is missing: {document_path}")
    if hash_file(document_path) != manifest.layout_document_hash:
        raise ValueError(
            "The finalized document no longer matches the reviewed layout; "
            "run finalize-layout again."
        )
    document = Document.model_validate(read_json(document_path))
    if document.job_id != manifest.job_id:
        raise ValueError(
            f"The finalized document belongs to {document.job_id}, not {manifest.job_id}."
        )
    return document


def _ensure_source_crops(manifest: JobManifest, document: Document) -> None:
    layout_path = _root() / manifest.layout_document_path
    if (
        layout_path.is_file() and manifest.layout_document_hash
        and hash_file(layout_path) != manifest.layout_document_hash
    ):
        raise ValueError("The reviewed layout document changed; run layout again.")
    layout_payload = read_json(layout_path) if layout_path.is_file() else {}
    job_uses_crops = any(
        isinstance(block, dict)
        and isinstance(block.get("extra"), dict)
        and block["extra"].get("source_crop") is not None
        for block in layout_payload.get("blocks", [])
    )
    if not job_uses_crops and not any(
        block.extra.get("source_crop") is not None for block in document.blocks
    ):
        return
    reviewed, _ = _assert_current_layout(manifest)
    if document.model_dump(mode="json") != reviewed.model_dump(mode="json"):
        raise LayoutOverrideError("source_crop document does not match the reviewed layout.")
    ensure_source_crop_media(
        document.blocks,
        source_pdf=_job_dir(manifest.job_id) / "source.pdf",
        asset_root=(_root() / manifest.mineru.content_list_path).parent,
        source_sha256=manifest.source.sha256,
    )


def _candidate_path(manifest: JobManifest) -> tuple[Path, Path, str]:
    if not manifest.bundle_path.strip():
        raise ValueError("任务缺少候选归档路径 bundle_path，请先运行 build。")
    bundle_path = (_root() / manifest.bundle_path).resolve()
    candidates = _job_dir(manifest.job_id) / "candidates"
    if not bundle_path.is_relative_to(candidates):
        raise ValueError(f"候选归档必须位于该任务目录内 {bundle_path}")
    parts = bundle_path.relative_to(candidates).parts
    if len(parts) != 4 or parts[1] != "papers" or parts[3] != "paper.json":
        raise ValueError(f"无效的候选归档路径 {bundle_path}")
    return bundle_path, candidates / parts[0], parts[2]


def _legacy_bundle_path(manifest: JobManifest, library_root: Path) -> Path:
    papers_root = (library_root / "papers").resolve()
    bundle_path = (_root() / manifest.bundle_path).resolve()
    if bundle_path.name != "paper.json" or bundle_path.parent.parent != papers_root:
        raise ValueError("旧任务的归档路径已失效，请使用已配置的知识库读取现有归档。")
    bundle = PaperBundle.model_validate(read_json(bundle_path))
    if bundle.job_id != manifest.job_id:
        raise ValueError("归档已经更新，请从正式论文库查看当前修订。")
    return bundle_path


def _finalized_inputs(manifest: JobManifest) -> tuple[Document, dict[str, str]]:
    reviewed, _ = _assert_current_layout(manifest)
    document = _load_finalized_document(manifest)
    if document != reviewed:
        raise ValueError("定稿文档与当前已审阅版面不一致，请重新运行 finalize-layout。")
    _ensure_source_crops(manifest, document)
    translations = load_translations(document, _root() / manifest.translation_dir)
    return document, translations


def _current_candidate(manifest: JobManifest) -> tuple[Path, Path, str]:
    bundle_path, library_root, paper_id = _candidate_path(manifest)
    bundle = PaperBundle.model_validate(read_json(bundle_path))
    document, translations = _finalized_inputs(manifest)
    if (
        bundle.bundle_revision != manifest.bundle_revision
        or bundle.document != document
        or {entry.id: entry.target for entry in bundle.translations} != translations
    ):
        raise ValueError("候选归档与当前定稿或译文不一致，请重新运行 build。")
    return bundle_path, library_root, paper_id


def _selected_items(
    client: ZoteroClient,
    item: str | None,
    collection: str | None,
    tag: str | None,
) -> list[tuple[Library, dict[str, Any]]]:
    selectors = [value is not None for value in (item, collection, tag)]
    if sum(selectors) != 1:
        raise typer.BadParameter("Pass exactly one of --item, --collection, or --tag.")
    if item is not None:
        matches = client.select_item(item)
        if not matches:
            raise ZoteroError(f"No Zotero item matched: {item}")
        if len(matches) > 1:
            candidates = "; ".join(
                f"{library.name}: {entry.get('key')} "
                f"{entry.get('data', {}).get('title', '')}"
                for library, entry in matches[:10]
            )
            raise ZoteroError(f"The item selector is ambiguous: {candidates}")
        return matches
    if collection is not None:
        matches = client.select_collection(collection)
        if not matches:
            raise ZoteroError(f"No collection or papers matched: {collection}")
        return matches
    assert tag is not None
    matches = client.select_tag(tag)
    if not matches:
        raise ZoteroError(f"No papers matched tag: {tag}")
    return matches


@app.command()
def preflight(
    tier: Annotated[ParseTier, typer.Option("--tier", help="MinerU 解析档位")] = ParseTier.STANDARD,
) -> None:
    """检查 Zotero、MinerU 运行环境、权重和 Poppler。"""
    failures: list[str] = []
    details: dict[str, Any] = {
        "python": sys.version.split()[0],
        "mineru": mineru_version(),
    }
    frontend_root = Path(__file__).parent / "web" / "dist"
    details["vue_assets"] = str(frontend_root)
    if not (frontend_root / "index.html").is_file() or not (
        frontend_root / ".vite" / "manifest.json"
    ).is_file():
        failures.append("缺少 Vue 构建产物，请运行 pnpm build。")
    try:
        with ZoteroClient() as client:
            details["zotero"] = client.preflight()
    except ZoteroError as exc:
        failures.append(str(exc))
    for name in ("pdftoppm", "pdftotext"):
        executable = executable_path(name)
        details[name] = str(executable or "")
        if executable is None:
            failures.append(f"Poppler 缺少 {name}。")
    try:
        runtime = prepare_runtime(tier.value)
        details["runtime"] = {
            "tier": runtime.tier,
            "device": runtime.device,
            "gpu_name": runtime.gpu_name,
            "small_backend": runtime.small_backend,
            "vlm_engine": runtime.vlm_engine,
            "model_dir": str(runtime.model_dir),
        }
        runtime.check_models()
        details["model_status"] = "verified"
    except MinerUError as exc:
        failures.append(str(exc))
    typer.echo(json.dumps(details, ensure_ascii=False, indent=2))
    if failures:
        for failure in failures:
            typer.echo(f"ERROR: {failure}", err=True)
        raise typer.Exit(1)
    typer.echo("预检通过。")


@app.command(name="render-pdf")
def render_pdf_command(
    pdf: Annotated[Path, typer.Option("--pdf", help="Source PDF path")],
    page: Annotated[int, typer.Option("--page", help="One-based PDF page number")],
    output: Annotated[Path, typer.Option("--output", help="PNG output path")],
    dpi: Annotated[int, typer.Option("--dpi")] = 150,
) -> None:
    """Render one source PDF page to a PNG for visual review."""
    try:
        typer.echo(str(render_pdf_page(pdf, output, page=page, dpi=dpi)))
    except ScreenshotError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command(name="render-web")
def render_web_command(
    url: Annotated[str, typer.Option("--url", help="Local preview file or reader URL")],
    output: Annotated[Path, typer.Option("--output", help="PNG output path")],
    width: Annotated[int, typer.Option("--width")] = 1440,
    height: Annotated[int, typer.Option("--height")] = 900,
    full_page: Annotated[bool, typer.Option("--full-page")] = False,
    selector: Annotated[str | None, typer.Option("--selector")] = None,
    wait_for: Annotated[str | None, typer.Option("--wait-for")] = None,
) -> None:
    """Capture a webpage with Chromium running in the active environment."""
    try:
        typer.echo(
            str(
                render_webpage(
                    url, output, width=width, height=height,
                    full_page=full_page, selector=selector, wait_for=wait_for,
                )
            )
        )
    except ScreenshotError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


def _prepare_one(
    client: ZoteroClient,
    selected: SelectedPaper,
    *,
    runtime: MinerURuntime,
    force_parse: bool,
) -> JobManifest:
    source_hash = hash_file(selected.pdf_path)
    item_key = str(selected.item.get("key", ""))
    attachment_key = str(selected.attachment.get("key", ""))
    parse_key = runtime.cache_key(source_hash)
    job_key = hash_text(f"{selected.library.prefix}:{parse_key}")
    job_id = (
        f"{slugify(selected.metadata.title, max_length=40)}-"
        f"{item_key.lower()}-{source_hash[:12]}-m4-{job_key[:12]}"
    )
    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    source = SourceReference(
        server_id=client.server_id,
        library_prefix=selected.library.prefix,
        item_key=item_key,
        item_version=int(selected.item.get("version") or 0),
        attachment_key=attachment_key,
        attachment_version=int(selected.attachment.get("version") or 0),
        original_path=str(selected.pdf_path.resolve()),
        sha256=source_hash,
    )
    with FileLock(job_dir / ".lock"):
        previous = _load_manifest(job_id) if _manifest_path(job_id).is_file() else None
        if previous is not None and previous.source.sha256 != source_hash:
            raise ValueError("任务 ID 对应的源 PDF 哈希发生冲突。")
        now = utc_now()
        manifest = (
            previous.model_copy(deep=True)
            if previous
            else JobManifest(
                job_id=job_id,
                created_at=now,
                updated_at=now,
                status="parsing",
                workspace=str(_root()),
                metadata=selected.metadata,
                source=source,
            )
        )
        if previous is None:
            _save_manifest(manifest)
        manifest.source = source
        manifest.metadata = selected.metadata
        try:
            source_copy = job_dir / "source.pdf"
            if not source_copy.is_file() or hash_file(source_copy) != source_hash:
                with TemporaryDirectory(dir=job_dir, prefix=".source-") as temporary:
                    staged_pdf = Path(temporary) / "source.pdf"
                    shutil.copy2(selected.pdf_path, staged_pdf)
                    if hash_file(staged_pdf) != source_hash:
                        raise ValueError("复制时 Zotero 附件已变化，请重新运行 prepare。")
                    staged_pdf.replace(source_copy)
            result = run_mineru(
                source_copy,
                job_dir / "mineru",
                runtime=runtime,
                source_sha256=source_hash,
                force=force_parse,
            )
            manifest.mineru = MinerURecord(
                version=result.version,
                tier=result.tier,
                parse_key=result.parse_key,
                result_sha256=result.result_sha256,
                command=result.command,
                content_list_path=relative_to(result.content_list_path, _root()),
                middle_json_path=relative_to(result.middle_json_path, _root()),
            )
            glossary_path = job_dir / "glossary.json"
            if not glossary_path.exists():
                atomic_write_json(glossary_path, Glossary(job_id=job_id).model_dump(mode="json"))
            inputs = _layout_inputs(manifest)
            report_path = _root() / manifest.layout_report_path
            layout_path = _root() / manifest.layout_document_path
            if (
                manifest.layout_input_hash == inputs.fingerprint
                and layout_path.is_file()
                and hash_file(layout_path) == manifest.layout_document_hash
                and report_path.is_file()
                and hash_file(report_path) == manifest.layout_report_hash
                and (_root() / manifest.layout_preview_path).is_file()
            ):
                report = read_json(report_path)
                manifest.error = "；".join(report["errors"])
                _save_manifest(manifest)
            else:
                report = _write_layout(manifest, inputs)
        except Exception as exc:
            active = previous or manifest
            active.error = str(exc)
            if not active.layout_document_path:
                active.status = "failed"
            _save_manifest(active)
            raise
    typer.echo(f"已准备任务 {job_id}，版面状态 {report['status']}，共 {report['blocks']} 个块。")
    typer.echo(f"版面预览 {_root() / manifest.layout_preview_path}")
    typer.echo(f"版面报告 {_root() / manifest.layout_report_path}")
    return manifest


@app.command()
def prepare(
    item: Annotated[str | None, typer.Option("--item", help="Zotero 条目 ID、链接或标题")] = None,
    collection: Annotated[
        str | None, typer.Option("--collection", help="合集 ID 或精确名称")
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="精确的 Zotero 标签")] = None,
    tier: Annotated[ParseTier, typer.Option("--tier", help="MinerU 解析档位")] = ParseTier.STANDARD,
    force_parse: Annotated[bool, typer.Option("--force-parse", help="重新解析 PDF")] = False,
) -> None:
    """复制 Zotero PDF，运行 MinerU 并生成版面审阅预览。"""
    failures: list[str] = []
    prepared = 0
    try:
        with ZoteroClient() as client:
            client.preflight()
            matches = _selected_items(client, item, collection, tag)
            runtime = prepare_runtime(tier.value)
            for library, raw in matches:
                try:
                    selected = client.resolve_paper(library, raw)
                    _prepare_one(client, selected, runtime=runtime, force_parse=force_parse)
                    prepared += 1
                except (ZoteroError, MinerUError, OSError, ValueError) as exc:
                    label = raw.get("data", {}).get("title") or raw.get("key")
                    failures.append(f"{label}：{exc}")
    except (ZoteroError, MinerUError, httpx.HTTPError) as exc:
        failures.append(str(exc))
    for failure in failures:
        typer.echo(f"错误 {failure}", err=True)
    if prepared == 0 or failures:
        raise typer.Exit(1)


@app.command(name="layout")
def layout_command(
    job: Annotated[str, typer.Option("--job", help="任务 ID")],
) -> None:
    """按最新校订重新生成源语言预览。"""
    try:
        with _locked_job(job) as manifest:
            report = _write_layout(manifest)
            display_report = {
                key: value for key, value in report.items() if key != "override_targets"
            }
            typer.echo(json.dumps(display_report, ensure_ascii=False, indent=2))
            typer.echo(f"版面预览 {_root() / manifest.layout_preview_path}")
            typer.echo(f"版面报告 {_root() / manifest.layout_report_path}")
            if report["status"] != "passed":
                raise typer.Exit(1)
    except (MinerUError, OSError, ValueError) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command(name="finalize-layout")
def finalize_layout_command(
    job: Annotated[str, typer.Option("--job", help="已审阅任务的 ID")],
) -> None:
    """锁定已审阅版面并写入翻译任务。"""
    try:
        with _locked_job(job) as manifest:
            document, _ = _assert_current_layout(manifest)
            job_dir = _job_dir(job)
            previous = _root() / manifest.translation_dir if manifest.translation_dir else None
            if previous is not None and not previous.resolve().is_relative_to(job_dir):
                raise ValueError("当前译文目录必须位于该任务目录内。")
            library_root = resolve_library_root(_root())
            with _stage_generation(job_dir / "reviewed") as (stage, destination):
                reuse_report = reconcile_translation_artifacts(
                    document,
                    task_dir=stage / "translation_tasks",
                    translation_dir=stage / "translations",
                    history_dir=job_dir / "translation_history",
                    archive_key=previous.parent.name if previous else "initial",
                    report_path=stage / "translation_reuse.json",
                    legacy_bundle_path=find_existing_archive(manifest.source, library_root),
                    legacy_jobs_root=job_dir.parent,
                    previous_translation_dir=previous,
                )
                write_document(document, stage / "document.json")
            manifest.document_path = relative_to(destination / "document.json", _root())
            manifest.translation_task_dir = relative_to(destination / "translation_tasks", _root())
            manifest.translation_dir = relative_to(destination / "translations", _root())
            manifest.translation_reuse_report = relative_to(
                destination / "translation_reuse.json", _root(),
            )
            _clear_candidate(manifest)
            manifest.status = "awaiting_translation"
            manifest.error = ""
            _save_manifest(manifest)
            typer.echo(json.dumps(reuse_report, ensure_ascii=False, indent=2))
            typer.echo(f"翻译任务 {_root() / manifest.translation_task_dir}")
            typer.echo(f"译文目录 {_root() / manifest.translation_dir}")
    except (
        LayoutOverrideError, MinerUError, OSError, PublicationError, TranslationError, ValueError,
    ) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command(name="build")
def build_command(
    job: Annotated[str, typer.Option("--job", help="已完成翻译的任务 ID")],
) -> None:
    """校验 Codex 译文并构建候选 Markdown 归档。"""
    try:
        with _locked_job(job) as manifest:
            if manifest.status not in {"awaiting_translation", "built", "verified", "published"}:
                raise ValueError("请先审阅版面并运行 finalize-layout。")
            document, translations = _finalized_inputs(manifest)
            existing = find_existing_archive(manifest.source, resolve_library_root(_root()))
            with _stage_generation(_job_dir(job) / "candidates") as (stage, destination):
                bundle = build_bundle(
                    document,
                    translations,
                    content_list_path=_root() / manifest.mineru.content_list_path,
                    library_root=stage,
                    paper_id=existing.parent.name if existing else None,
                )
                bundle_relative = bundle.bundle_path.relative_to(stage)
            bundle_path = destination / bundle_relative
            manifest.bundle_path = relative_to(bundle_path, _root())
            manifest.bundle_revision = bundle.revision
            manifest.verification_report_path = ""
            manifest.status = "built"
            manifest.error = ""
            _save_manifest(manifest)
            typer.echo(f"已构建候选归档 {bundle_path} ({bundle.revision})")
    except (
        BundleError, LayoutOverrideError, MinerUError, OSError, PublicationError, TranslationError,
        ValueError,
    ) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc


def _verify_archive(job_id: str, bundle_path: Path, library_root: Path) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "status": "passed",
        "bundle": verify_bundle(bundle_path),
        "http": verify_http_app(library_root=library_root, paper_id=bundle_path.parent.name),
    }


@app.command()
def verify(
    job: Annotated[str, typer.Option("--job", help="候选归档的任务 ID")],
) -> None:
    """核验候选归档及其 HTTP 路由，旧任务可核验现有正式归档。"""
    try:
        loaded = _load_manifest(job)
        if loaded.schema_version < JOB_SCHEMA_VERSION:
            library_root = resolve_library_root(_root())
            path = _legacy_bundle_path(loaded, library_root)
            report = _verify_archive(job, path, library_root)
        else:
            with _locked_job(job) as manifest:
                if manifest.status not in {"built", "verified", "published"}:
                    raise ValueError("请先为当前定稿运行 build。")
                bundle_path, library_root, _ = _current_candidate(manifest)
                report = _verify_archive(job, bundle_path, library_root)
                report_path = library_root / "verification.json"
                atomic_write_json(report_path, report)
                manifest.verification_report_path = relative_to(report_path, _root())
                if manifest.status != "published":
                    manifest.status = "verified"
                _save_manifest(manifest)
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    except (
        BundleVerificationError, LayoutOverrideError, MinerUError, OSError,
        ServerError, TranslationError, ValueError,
    ) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def publish(
    job: Annotated[str, typer.Option("--job", help="已核验的候选归档任务 ID")],
    replace_revision: Annotated[
        str | None, typer.Option("--replace-revision", help="已审阅并确认替换的正式修订号")
    ] = None,
) -> None:
    """将已核验的候选写入正式论文库。"""
    try:
        with _locked_job(job) as manifest:
            if manifest.status not in {"verified", "published"}:
                raise ValueError("请先运行 verify 核验候选归档。")
            bundle_path, candidate_root, _ = _current_candidate(manifest)
            report_path = candidate_root / "verification.json"
            if (_root() / manifest.verification_report_path) != report_path:
                raise ValueError("找不到候选归档的核验报告，请重新运行 verify。")
            report = read_json(report_path)
            verified_bundle = report.get("bundle") if isinstance(report, dict) else None
            if (
                not isinstance(verified_bundle, dict)
                or report.get("job_id") != job
                or report.get("status") != "passed"
                or verified_bundle.get("bundle_revision") != manifest.bundle_revision
            ):
                raise ValueError("候选归档与核验报告不一致，请重新运行 verify。")
            published = publish_candidate(
                bundle_path,
                library_root=resolve_library_root(_root()),
                expected_revision=replace_revision,
            )
            manifest.published_bundle_path = relative_to(published.bundle_path, _root())
            manifest.published_revision = manifest.bundle_revision
            manifest.status = "published"
            manifest.error = ""
            _save_manifest(manifest)
            typer.echo(json.dumps(published.report, ensure_ascii=False, indent=2))
    except PublicationError as exc:
        if exc.report is not None:
            typer.echo(json.dumps(exc.report, ensure_ascii=False, indent=2))
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc
    except (LayoutOverrideError, MinerUError, OSError, TranslationError, ValueError) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def serve(
    port: Annotated[
        int,
        typer.Option("--port", min=1, max=65535, help="HTTP 端口"),
    ] = 8765,
    host: Annotated[str, typer.Option("--host", help="HTTP 监听地址")] = "0.0.0.0",
    job: Annotated[str | None, typer.Option("--job", help="预览指定任务的候选归档")] = None,
) -> None:
    """提供只读 Vue 论文库，或预览指定任务的候选归档。"""
    try:
        if job is None:
            library_root = resolve_library_root(_root())
        else:
            candidate, library_root, _ = _candidate_path(_load_manifest(job))
            if not candidate.is_file():
                raise ValueError("找不到候选归档，请先运行 build。")
        application = create_app(library_root=library_root)
    except (OSError, ServerError, ValueError) as exc:
        typer.echo(f"错误 {exc}", err=True)
        raise typer.Exit(1) from exc
    uvicorn.run(application, host=host, port=port)


@app.command()
def status(
    job: Annotated[str | None, typer.Option("--job", help="任务 ID，可省略")] = None,
) -> None:
    """查看已保存的任务状态及产物位置。"""
    paths = (
        [_manifest_path(job)]
        if job
        else sorted((_root() / ".work" / "jobs").glob("*/manifest.json"))
    )
    if not paths or not any(path.is_file() for path in paths):
        typer.echo("未找到任务。")
        return
    records: list[dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        manifest = JobManifest.model_validate(migrate_job_manifest(read_json(path)))
        records.append(
            {
                "job_id": manifest.job_id,
                "status": manifest.status,
                "title": manifest.metadata.title,
                "updated_at": manifest.updated_at,
                "mineru_version": manifest.mineru.version,
                "tier": manifest.mineru.tier,
                "layout_preview": manifest.layout_preview_path,
                "translation_tasks": manifest.translation_task_dir,
                "translations": manifest.translation_dir,
                "bundle": manifest.bundle_path,
                "bundle_revision": manifest.bundle_revision,
                "published_bundle": manifest.published_bundle_path,
                "published_revision": manifest.published_revision,
                "url": f"/papers/{Path(manifest.bundle_path).parent.name}/"
                if manifest.bundle_path
                else "",
                "error": manifest.error,
            }
        )
    typer.echo(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
