from __future__ import annotations

import json
from pathlib import Path

import pytest
from pypdf import PdfWriter
from test_mineru_runner import write_result
from test_pipeline import prepared_document
from typer.testing import CliRunner

from pdf2html import cli, mineru_runner
from pdf2html.bundle import build_bundle
from pdf2html.cli import app
from pdf2html.mineru_runner import MinerUError, MinerURuntime
from pdf2html.models import JobManifest, PaperMetadata
from pdf2html.util import atomic_write_json, read_json, relative_to, utc_now
from pdf2html.zotero import Library, SelectedPaper, ZoteroClient


@pytest.fixture(autouse=True)
def isolate_knowledge_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PDF2HTML_KNOWLEDGE_ROOT", raising=False)


@pytest.fixture
def selected_paper(tmp_path: Path) -> SelectedPaper:
    source_pdf = tmp_path / "source.pdf"
    with PdfWriter() as writer:
        for _ in range(3):
            writer.add_blank_page(612, 792)
        writer.write(source_pdf)
    return SelectedPaper(
        Library("users/0", "Library"),
        {"key": "ABCD2345"},
        {"key": "EFGH6789"},
        source_pdf,
        PaperMetadata(title="Routing Networks"),
    )


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MinerURuntime:
    instance = MinerURuntime(
        version="4.3.0",
        tier="basic",
        device="cpu",
        small_backend="onnx",
        vlm_engine="llama-cpp",
        model_dir=tmp_path / "models",
    )
    monkeypatch.setattr(MinerURuntime, "check_models", lambda self: "ok")
    monkeypatch.setattr(
        mineru_runner, "_run_worker", lambda command, **_: write_result(Path(command[-2]))
    )
    return instance


def _make_job(
    workspace: Path,
    selected_paper: SelectedPaper,
    runtime: MinerURuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> JobManifest:
    monkeypatch.setattr(cli, "_root", lambda: workspace)
    with ZoteroClient() as client:
        prepared = cli._prepare_one(client, selected_paper, runtime=runtime, force_parse=False)
    finalized = CliRunner().invoke(app, ["finalize-layout", "--job", prepared.job_id])
    assert finalized.exit_code == 0, finalized.output
    manifest = cli._load_manifest(prepared.job_id)
    for task in (workspace / manifest.translation_dir).glob("part-*.json"):
        payload = read_json(task)
        for entry in payload["translations"]:
            entry["target"] = f"译文：{entry['source']}"
        atomic_write_json(task, payload)
    return manifest


def test_cli_build_verify_serve_and_publish(
    tmp_path: Path,
    selected_paper: SelectedPaper,
    runtime: MinerURuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    knowledge_root = tmp_path / "Research" / "knowledge"
    monkeypatch.setenv("PDF2HTML_KNOWLEDGE_ROOT", str(knowledge_root))
    manifest = _make_job(tmp_path, selected_paper, runtime, monkeypatch)
    runner = CliRunner()

    built = runner.invoke(app, ["build", "--job", manifest.job_id])
    assert built.exit_code == 0, built.output
    saved = cli._load_manifest(manifest.job_id)
    bundle_path = tmp_path / saved.bundle_path
    assert bundle_path.parent.name == "routing-networks-abcd2345"
    assert bundle_path.is_relative_to(cli._job_dir(manifest.job_id) / "candidates")
    assert not knowledge_root.exists()

    premature = runner.invoke(app, ["publish", "--job", manifest.job_id])
    assert premature.exit_code == 1
    assert not knowledge_root.exists()
    verified = runner.invoke(app, ["verify", "--job", manifest.job_id])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.output)["status"] == "passed"

    served: list[tuple[Path, str, int]] = []

    def capture_run(application: object, *, host: str, port: int) -> None:
        library = application.state.registry.library_root  # type: ignore[attr-defined]
        served.append((library, host, port))

    monkeypatch.setattr(cli.uvicorn, "run", capture_run)
    default_server = runner.invoke(app, ["serve"])
    assert default_server.exit_code == 0, default_server.output
    candidate_server = runner.invoke(
        app, ["serve", "--job", manifest.job_id, "--host", "127.0.0.1", "--port", "8876"]
    )
    assert candidate_server.exit_code == 0, candidate_server.output
    assert served == [
        ((knowledge_root / "library").resolve(), "0.0.0.0", 8765),
        (bundle_path.parents[2], "127.0.0.1", 8876),
    ]

    published = runner.invoke(app, ["publish", "--job", manifest.job_id])
    assert published.exit_code == 0, published.output
    expected = knowledge_root / "library" / "papers" / bundle_path.parent.name / "paper.json"
    assert expected.read_bytes() == bundle_path.read_bytes()
    assert cli._load_manifest(manifest.job_id).status == "published"


def test_cli_rejects_stale_translations_and_out_of_job_candidate(
    tmp_path: Path,
    selected_paper: SelectedPaper,
    runtime: MinerURuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = _make_job(tmp_path, selected_paper, runtime, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(app, ["build", "--job", manifest.job_id]).exit_code == 0
    assert runner.invoke(app, ["verify", "--job", manifest.job_id]).exit_code == 0

    translation = next((tmp_path / manifest.translation_dir).glob("part-*.json"))
    payload = read_json(translation)
    payload["translations"][0]["target"] += "，已更正"
    atomic_write_json(translation, payload)
    published = runner.invoke(app, ["publish", "--job", manifest.job_id])
    assert published.exit_code == 1
    assert "候选归档与当前定稿或译文不一致" in published.output
    assert not (tmp_path / "output").exists()

    saved = cli._load_manifest(manifest.job_id)
    saved.bundle_path = "other-job/papers/routing-networks-abcd2345/paper.json"
    cli._save_manifest(saved)
    verified = runner.invoke(app, ["verify", "--job", manifest.job_id])
    assert verified.exit_code == 1
    assert "候选归档必须位于该任务目录内" in verified.output


def test_failed_prepare_preserves_last_reviewed_job(
    tmp_path: Path,
    selected_paper: SelectedPaper,
    runtime: MinerURuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous = _make_job(tmp_path, selected_paper, runtime, monkeypatch)

    def fail(*args: object, **kwargs: object) -> None:
        raise MinerUError("模拟引擎失败")

    monkeypatch.setattr(mineru_runner, "_run_worker", fail)
    with (
        ZoteroClient() as client,
        pytest.raises(MinerUError, match="模拟引擎失败"),
    ):
        cli._prepare_one(client, selected_paper, runtime=runtime, force_parse=True)
    active = cli._load_manifest(previous.job_id)
    assert active.mineru == previous.mineru
    assert active.status == "awaiting_translation"
    assert active.translation_dir == previous.translation_dir
    assert active.layout_document_hash == previous.layout_document_hash
    assert "模拟引擎失败" in active.error


def test_cli_verifies_legacy_archive_without_changing_old_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    document, content_path = prepared_document(tmp_path)
    bundle = build_bundle(
        document,
        {segment.id: f"译文：{segment.source}" for segment in document.segments},
        content_list_path=content_path,
        library_root=tmp_path / "output" / "library",
    )
    manifest = JobManifest(
        schema_version=5,
        job_id=document.job_id,
        created_at=utc_now(),
        updated_at=utc_now(),
        status="verified",
        workspace=str(tmp_path),
        metadata=document.metadata,
        source=document.source,
        bundle_path=relative_to(bundle.bundle_path, tmp_path),
        bundle_revision=bundle.revision,
    )
    cli._save_manifest(manifest)
    manifest_path = cli._manifest_path(manifest.job_id)
    before = manifest_path.read_bytes()
    runner = CliRunner()
    verified = runner.invoke(app, ["verify", "--job", manifest.job_id])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.output)["bundle"]["bundle_revision"] == bundle.revision
    rebuild = runner.invoke(app, ["build", "--job", manifest.job_id])
    assert rebuild.exit_code == 1
    assert "请用 prepare 创建新版任务" in rebuild.output
    assert manifest_path.read_bytes() == before


def test_cli_verify_rejects_empty_bundle_path(
    tmp_path: Path,
    selected_paper: SelectedPaper,
    runtime: MinerURuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = _make_job(tmp_path, selected_paper, runtime, monkeypatch)
    manifest.status = "built"
    cli._save_manifest(manifest)

    result = CliRunner().invoke(app, ["verify", "--job", manifest.job_id])
    assert result.exit_code == 1
    assert "bundle_path" in result.output


def test_serve_reports_invalid_local_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pdf2html.local.toml").write_text("knowledge_root = [", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path.resolve())

    result = CliRunner().invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "Invalid TOML" in result.output
