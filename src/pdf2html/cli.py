from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Annotated, Any, cast

import httpx
import typer
import uvicorn
from pydantic import ValidationError

from .bundle import BundleError, build_bundle
from .config import ConfigurationError, resolve_library_root
from .document import build_document, write_document
from .layout import LayoutOverrideError, ensure_source_crop_media, load_layout_overrides
from .mineru_runner import (
    MinerUError,
    executable_path,
    find_middle_json,
    mineru_version,
    run_mineru,
)
from .models import (
    Document,
    Glossary,
    JobManifest,
    MinerURecord,
    SourceReference,
    migrate_job_manifest,
)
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
    help="Build an offline bilingual reading library from Zotero PDFs.",
    no_args_is_help=True,
)

LAYOUT_PIPELINE_VERSION = "10"


def _root() -> Path:
    return Path.cwd().resolve()


def _job_dir(job_id: str) -> Path:
    return _root() / ".work" / "jobs" / job_id


def _manifest_path(job_id: str) -> Path:
    return _job_dir(job_id) / "manifest.json"


def _load_manifest(job_id: str) -> JobManifest:
    path = _manifest_path(job_id)
    if not path.is_file():
        raise typer.BadParameter(f"Unknown job: {job_id}")
    return JobManifest.model_validate(migrate_job_manifest(read_json(path)))


def _save_manifest(manifest: JobManifest) -> None:
    manifest.schema_version = 5
    manifest.updated_at = utc_now()
    atomic_write_json(_manifest_path(manifest.job_id), manifest.model_dump(mode="json"))


def _layout_inputs(
    manifest: JobManifest,
) -> tuple[Path, str, Path | None, str, Path, str, Path, str, str]:
    source_copy = _job_dir(manifest.job_id) / "source.pdf"
    if not source_copy.is_file() or hash_file(source_copy) != manifest.source.sha256:
        raise ValueError("The job source PDF is missing or its SHA-256 changed.")
    content_path = _root() / manifest.mineru.content_list_path
    if not content_path.is_file():
        raise ValueError(f"MinerU content list is missing: {content_path}")
    content_hash = hash_file(content_path)
    middle_path = (
        _root() / manifest.mineru.middle_json_path
        if manifest.mineru.middle_json_path
        else find_middle_json(_job_dir(manifest.job_id) / "mineru")
    )
    if middle_path is not None and middle_path.is_file():
        manifest.mineru.middle_json_path = relative_to(middle_path, _root())
        middle_hash = hash_file(middle_path)
    else:
        middle_path = None
        middle_hash = ""
    override_path = _job_dir(manifest.job_id) / "layout_overrides.json"
    override_hash = hash_file(override_path) if override_path.is_file() else ""
    correction_path = _job_dir(manifest.job_id) / "text_corrections.json"
    correction_hash = hash_file(correction_path) if correction_path.is_file() else ""
    input_hash = hash_text(
        ":".join(
            (
                LAYOUT_PIPELINE_VERSION,
                manifest.source.sha256,
                content_hash,
                middle_hash,
                override_hash,
                correction_hash,
            )
        )
    )
    return (
        content_path,
        content_hash,
        middle_path,
        middle_hash,
        override_path,
        override_hash,
        correction_path,
        correction_hash,
        input_hash,
    )


def _write_layout(manifest: JobManifest) -> dict[str, Any]:
    (
        content_path,
        content_hash,
        middle_path,
        middle_hash,
        override_path,
        override_hash,
        correction_path,
        correction_hash,
        input_hash,
    ) = _layout_inputs(manifest)
    override_errors: list[str] = []
    overrides = None
    try:
        overrides = load_layout_overrides(
            override_path,
            job_id=manifest.job_id,
            source_sha256=manifest.source.sha256,
            content_sha256=content_hash,
        )
        corrections = load_text_corrections(
            correction_path,
            job_id=manifest.job_id,
            source_sha256=manifest.source.sha256,
            content_sha256=content_hash,
        )
        document = build_document(
            job_id=manifest.job_id,
            metadata=manifest.metadata,
            source=manifest.source,
            content_list_path=content_path,
            middle_json_path=middle_path,
            content_sha256=content_hash,
            overrides=overrides,
            text_corrections=corrections,
            source_pdf=_job_dir(manifest.job_id) / "source.pdf",
        )
    except (LayoutOverrideError, TextCorrectionError) as exc:
        override_errors.append(str(exc))
        document = build_document(
            job_id=manifest.job_id,
            metadata=manifest.metadata,
            source=manifest.source,
            content_list_path=content_path,
            middle_json_path=middle_path,
            content_sha256=content_hash,
            source_pdf=_job_dir(manifest.job_id) / "source.pdf",
        )
    document.layout_info.update(
        {
            "pipeline_version": LAYOUT_PIPELINE_VERSION,
            "layout_input_hash": input_hash,
            "overrides_sha256": override_hash,
            "text_corrections_sha256": correction_hash,
            "middle_sha256": middle_hash,
        }
    )
    job_dir = _job_dir(manifest.job_id)
    layout_document_path = job_dir / "layout_document.json"
    layout_report_path = job_dir / "layout_report.json"
    preview_root = job_dir / "layout_preview"
    write_document(document, layout_document_path)
    preview_path = build_layout_preview(
        document,
        content_list_path=content_path,
        preview_root=preview_root,
    )
    report = write_structure_report(
        document,
        layout_report_path,
        extra_errors=override_errors,
    )
    manifest.layout_document_path = relative_to(layout_document_path, _root())
    manifest.layout_preview_path = relative_to(preview_path, _root())
    manifest.layout_report_path = relative_to(layout_report_path, _root())
    manifest.layout_overrides_path = relative_to(override_path, _root())
    manifest.layout_input_hash = input_hash
    manifest.layout_document_hash = hash_file(layout_document_path)
    manifest.translation_task_dir = ""
    manifest.status = (
        "awaiting_layout_review" if report["status"] == "passed" else "layout_review_required"
    )
    manifest.error = "; ".join(report["errors"])
    manifest.warnings = list(report["warnings"])
    _save_manifest(manifest)
    return report


def _assert_current_layout(manifest: JobManifest) -> tuple[Document, dict[str, Any]]:
    _, _, _, _, _, _, _, _, input_hash = _layout_inputs(manifest)
    if input_hash != manifest.layout_input_hash:
        raise ValueError(
            "Layout inputs changed; run the layout command and review the preview again."
        )
    layout_path = _root() / manifest.layout_document_path
    report_path = _root() / manifest.layout_report_path
    if not layout_path.is_file() or not report_path.is_file():
        raise ValueError("Layout artifacts are missing; run the layout command first.")
    if hash_file(layout_path) != manifest.layout_document_hash:
        raise ValueError("The reviewed layout document changed; run layout again.")
    report_raw = read_json(report_path)
    if not isinstance(report_raw, dict) or report_raw.get("status") != "passed":
        raise ValueError("Layout validation has not passed.")
    document = Document.model_validate(read_json(layout_path))
    current_report = structure_report(document)
    if current_report["status"] != "passed":
        raise ValueError("The reviewed layout document no longer passes structural validation.")
    return document, current_report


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


def _manifest_bundle_path(manifest: JobManifest) -> tuple[Path, str]:
    if not manifest.bundle_path.strip():
        raise ValueError(
            "The job manifest has no bundle_path; run build again before verify."
        )
    bundle_path = Path(manifest.bundle_path)
    if not bundle_path.is_absolute():
        bundle_path = _root() / bundle_path
    bundle_path = bundle_path.resolve()
    library_root = resolve_library_root(_root()).resolve()
    papers_root = library_root / "papers"
    try:
        relative = bundle_path.relative_to(papers_root)
    except ValueError as exc:
        raise ValueError(
            f"The manifest bundle_path resolves outside the configured library "
            f"{library_root}: {bundle_path}. Rebuild the job or migrate its bundle "
            "to the configured knowledge repository."
        ) from exc
    if len(relative.parts) != 2 or relative.parts[1] != "paper.json":
        raise ValueError(
            f"The manifest bundle_path must resolve to "
            f"{papers_root / '<paper-id>' / 'paper.json'}: {bundle_path}. "
            "Rebuild the job or migrate its bundle to the configured knowledge repository."
        )
    return bundle_path, relative.parts[0]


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
def preflight() -> None:
    """Check Zotero, MinerU, Poppler, Python, and CUDA before a paper job."""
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
        failures.append("Vue distribution assets are missing; run `pnpm build`.")
    try:
        with ZoteroClient() as client:
            details["zotero"] = client.preflight()
    except ZoteroError as exc:
        failures.append(str(exc))
    mineru_exe = executable_path("mineru")
    poppler_exe = executable_path("pdftoppm")
    details["mineru_executable"] = str(mineru_exe or "")
    details["pdftoppm_executable"] = str(poppler_exe or "")
    if mineru_exe is None or not details["mineru"]:
        failures.append("MinerU is not installed in the active Pixi environment.")
    if poppler_exe is None:
        failures.append("Poppler pdftoppm is not installed in the active Pixi environment.")
    try:
        import torch

        torch_module = cast(Any, torch)

        details["torch"] = {
            "version": torch.__version__,
            "cuda_version": torch_module.version.cuda,
            "cuda_available": torch_module.cuda.is_available(),
            "device": torch_module.cuda.get_device_name(0)
            if torch_module.cuda.is_available()
            else "",
        }
        if not torch_module.cuda.is_available():
            failures.append("CUDA-enabled PyTorch is required for the configured MinerU backend.")
    except ImportError:
        failures.append("PyTorch is not installed.")
    typer.echo(json.dumps(details, ensure_ascii=False, indent=2))
    if failures:
        for failure in failures:
            typer.echo(f"ERROR: {failure}", err=True)
        raise typer.Exit(1)
    typer.echo("Preflight passed.")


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
    backend: str,
    effort: str,
    force_parse: bool,
) -> JobManifest:
    source_hash = hash_file(selected.pdf_path)
    item_key = str(selected.item.get("key", ""))
    attachment_key = str(selected.attachment.get("key", ""))
    job_id = (
        f"{slugify(selected.metadata.title, max_length=40)}-"
        f"{item_key.lower()}-{source_hash[:12]}"
    )
    job_dir = _job_dir(job_id)
    source_copy = job_dir / "source.pdf"
    job_dir.mkdir(parents=True, exist_ok=True)
    if not source_copy.is_file() or hash_file(source_copy) != source_hash:
        shutil.copy2(selected.pdf_path, source_copy)
    now = utc_now()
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
    manifest_path = _manifest_path(job_id)
    if manifest_path.is_file():
        manifest = JobManifest.model_validate(migrate_job_manifest(read_json(manifest_path)))
        manifest.status = "parsing"
        manifest.error = ""
        manifest.source = source
        manifest.metadata = selected.metadata
    else:
        manifest = JobManifest(
            job_id=job_id,
            created_at=now,
            updated_at=now,
            status="parsing",
            workspace=str(_root()),
            metadata=selected.metadata,
            source=source,
        )
    _save_manifest(manifest)
    mineru_dir = job_dir / "mineru"
    try:
        content_list, command = run_mineru(
            source_copy,
            mineru_dir,
            backend=backend,
            effort=effort,
            force=force_parse,
        )
        glossary_path = job_dir / "glossary.json"
        if not glossary_path.exists():
            atomic_write_json(
                glossary_path,
                Glossary(job_id=job_id).model_dump(mode="json"),
            )
        manifest.mineru = MinerURecord(
            version=mineru_version(),
            backend=backend,
            effort=effort,
            command=command or manifest.mineru.command,
            content_list_path=relative_to(content_list, _root()),
            middle_json_path=(
                relative_to(middle_path, _root())
                if (middle_path := find_middle_json(mineru_dir)) is not None
                else ""
            ),
        )
        manifest.document_path = ""
        report = _write_layout(manifest)
        typer.echo(
            f"Prepared {job_id}: layout {report['status']}, "
            f"{report['blocks']} blocks and {report['figure_groups']} figure groups."
        )
        typer.echo(f"Layout preview: {_root() / manifest.layout_preview_path}")
        typer.echo(f"Layout report: {_root() / manifest.layout_report_path}")
        return manifest
    except Exception as exc:
        manifest.status = "failed"
        manifest.error = str(exc)
        _save_manifest(manifest)
        raise


@app.command()
def prepare(
    item: Annotated[str | None, typer.Option("--item", help="Item key, link, or title")] = None,
    collection: Annotated[
        str | None, typer.Option("--collection", help="Collection key or exact name")
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="Exact Zotero tag")] = None,
    backend: Annotated[str, typer.Option("--backend")] = "hybrid-engine",
    effort: Annotated[str, typer.Option("--effort")] = "medium",
    force_parse: Annotated[bool, typer.Option("--force-parse")] = False,
) -> None:
    """Copy selected PDFs, run MinerU, and create a layout review preview."""
    if backend not in {"hybrid-engine", "vlm-engine", "pipeline"}:
        raise typer.BadParameter("Unsupported local backend.")
    if effort not in {"medium", "high"}:
        raise typer.BadParameter("--effort must be medium or high.")
    failures: list[str] = []
    prepared = 0
    try:
        with ZoteroClient() as client:
            client.preflight()
            matches = _selected_items(client, item, collection, tag)
            for library, raw in matches:
                try:
                    selected = client.resolve_paper(library, raw)
                    _prepare_one(
                        client,
                        selected,
                        backend=backend,
                        effort=effort,
                        force_parse=force_parse,
                    )
                    prepared += 1
                except (ZoteroError, MinerUError, ValueError) as exc:
                    label = raw.get("data", {}).get("title") or raw.get("key")
                    failures.append(f"{label}: {exc}")
                    if item is not None:
                        raise
    except (ZoteroError, MinerUError, httpx.HTTPError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc
    for failure in failures:
        typer.echo(f"ERROR: {failure}", err=True)
    if prepared == 0 or failures:
        raise typer.Exit(1)


@app.command(name="layout")
def layout_command(
    job: Annotated[str, typer.Option("--job", help="Prepared job ID")],
) -> None:
    """Reapply deterministic repairs and overrides, then refresh the source preview."""
    try:
        manifest = _load_manifest(job)
        report = _write_layout(manifest)
        display_report = {key: value for key, value in report.items() if key != "override_targets"}
        typer.echo(json.dumps(display_report, ensure_ascii=False, indent=2))
        typer.echo(f"Layout preview: {_root() / manifest.layout_preview_path}")
        if report["status"] != "passed":
            raise typer.Exit(1)
    except (ValidationError, OSError, ValueError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command(name="finalize-layout")
def finalize_layout_command(
    job: Annotated[str, typer.Option("--job", help="Reviewed job ID")],
) -> None:
    """Lock an unchanged reviewed layout and create translation artifacts."""
    try:
        manifest = _load_manifest(job)
        document, _ = _assert_current_layout(manifest)
        job_dir = _job_dir(job)
        document_path = job_dir / "document.json"
        task_dir = job_dir / "translation_tasks"
        translation_dir = job_dir / "translations"
        reuse_report_path = job_dir / "translation_reuse.json"
        old_document_path = job_dir / "document.json"
        archive_key = (
            hash_file(old_document_path)[:16]
            if old_document_path.is_file()
            else "initial"
        )
        reuse_report = reconcile_translation_artifacts(
            document,
            task_dir=task_dir,
            translation_dir=translation_dir,
            history_dir=job_dir / "translation_history",
            archive_key=archive_key,
            report_path=reuse_report_path,
        )
        write_document(document, document_path)
        manifest.document_path = relative_to(document_path, _root())
        manifest.translation_task_dir = relative_to(task_dir, _root())
        manifest.translation_dir = relative_to(translation_dir, _root())
        manifest.translation_reuse_report = relative_to(reuse_report_path, _root())
        manifest.status = "awaiting_translation"
        manifest.error = ""
        _save_manifest(manifest)
        typer.echo(f"Finalized layout: {document_path}")
        typer.echo(json.dumps(reuse_report, ensure_ascii=False, indent=2))
        typer.echo(f"Translation tasks: {task_dir}")
    except (ValidationError, OSError, ValueError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command(name="build")
def build_command(
    job: Annotated[str, typer.Option("--job", help="Prepared job ID")],
) -> None:
    """Validate Codex translations and build a deterministic Markdown bundle."""
    try:
        manifest = _load_manifest(job)
        if manifest.status not in {"awaiting_translation", "built", "verified"}:
            raise ValueError("The layout must be finalized before build.")
        translation_dir = _root() / manifest.translation_dir
        content_list_path = _root() / manifest.mineru.content_list_path
        document = _load_finalized_document(manifest)
        _ensure_source_crops(manifest, document)
        translations = load_translations(document, translation_dir)
        bundle = build_bundle(
            document,
            translations,
            content_list_path=content_list_path,
            library_root=resolve_library_root(_root()),
        )
        manifest.bundle_path = relative_to(bundle.bundle_path, _root())
        manifest.bundle_revision = bundle.revision
        manifest.status = "built"
        manifest.error = ""
        _save_manifest(manifest)
        typer.echo(f"Built bundle {bundle.bundle_path} ({bundle.revision})")
    except (
        BundleError, LayoutOverrideError, ValidationError, TranslationError, OSError, ValueError
    ) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def verify(
    job: Annotated[str, typer.Option("--job", help="Built job ID")],
) -> None:
    """Verify the Markdown bundle and its read-only HTTP routes."""
    try:
        manifest = _load_manifest(job)
        if manifest.status not in {"built", "verified"}:
            raise ValueError("Build the finalized paper before verification.")
        bundle_path, paper_id = _manifest_bundle_path(manifest)
        bundle_report = verify_bundle(bundle_path)
        document = Document.model_validate(read_json(bundle_path)["document"])
        _ensure_source_crops(manifest, document)
        http_report = verify_http_app(
            library_root=resolve_library_root(_root()),
            paper_id=paper_id,
        )
        report = {
            "job_id": manifest.job_id,
            "status": "passed",
            "bundle": bundle_report,
            "http": http_report,
        }
        report_path = _job_dir(job) / "verification.json"
        atomic_write_json(report_path, report)
        manifest.verification_report_path = relative_to(report_path, _root())
        manifest.status = "verified"
        _save_manifest(manifest)
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    except (
        BundleVerificationError,
        LayoutOverrideError,
        ValidationError,
        OSError,
        ServerError,
        ValueError,
    ) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def serve(
    port: Annotated[
        int,
        typer.Option("--port", min=1, max=65535, help="HTTP 端口"),
    ] = 8765,
    host: Annotated[str, typer.Option("--host", help="HTTP 监听地址")] = "0.0.0.0",
) -> None:
    """在指定地址提供只读 Vue 论文库。"""
    try:
        application = create_app(library_root=resolve_library_root(_root()))
    except (ConfigurationError, OSError, ServerError, ValueError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc
    uvicorn.run(application, host=host, port=port)


@app.command()
def status(
    job: Annotated[str | None, typer.Option("--job", help="Optional job ID")] = None,
) -> None:
    """Show durable job state."""
    paths = (
        [_manifest_path(job)]
        if job
        else sorted((_root() / ".work" / "jobs").glob("*/manifest.json"))
    )
    if not paths or not any(path.is_file() for path in paths):
        typer.echo("No jobs found.")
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
                "bundle": manifest.bundle_path,
                "bundle_revision": manifest.bundle_revision,
                "url": f"/papers/{Path(manifest.bundle_path).parent.name}/"
                if manifest.bundle_path
                else "",
                "error": manifest.error,
            }
        )
    typer.echo(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
