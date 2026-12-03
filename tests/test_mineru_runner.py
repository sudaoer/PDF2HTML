from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pypdf import PdfWriter

from pdf2html import mineru_runner
from pdf2html.mineru_runner import (
    CONTENT_LIST,
    MIDDLE_JSON,
    STRUCTURED_CONTENT,
    MinerUError,
    MinerURuntime,
    run_mineru,
    verify_mineru_result,
)
from pdf2html.util import atomic_write_json, hash_file


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MinerURuntime:
    monkeypatch.setattr(MinerURuntime, "check_models", lambda self: "ok")
    return MinerURuntime(
        version=mineru_runner.MINERU_VERSION,
        tier="basic",
        device="cpu",
        small_backend="onnx",
        vlm_engine="llama-cpp",
        model_dir=tmp_path / "models",
    )


@pytest.fixture
def source_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "source.pdf"
    with PdfWriter() as writer:
        for _ in range(3):
            writer.add_blank_page(612, 792)
        writer.write(path)
    return path


def write_result(
    directory: Path, *, text: str = "test", pages: int = 3, include_image: bool = True
) -> None:
    image_path = "images/page_0_image_0.png"
    body = {"type": "image_body", "image_path": image_path}
    blocks = [{"type": "image", "content": [body]}]
    middle_pages = [
        {"page_idx": index, "blocks": blocks if index == 0 else []}
        for index in range(pages)
    ]
    middle = {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "is_full_document": True,
        "metadata": {
            "file_suffix": "pdf",
            "producer": {"name": "mineru", "version": "4.3.0"},
        },
        "extensions": {
            "mineru": {"tier": "basic", "parse_mode": "txt"},
            "docvortex_layout": {
                "version": 1,
                "pages": [
                    {"page_idx": index, "width_pt": 612, "height_pt": 792}
                    for index in range(pages)
                ],
            },
        },
        "pages": middle_pages,
    }
    content = [
        [
            {
                "type": "image",
                "content": {
                    "image_source": {"path": image_path},
                    "image_caption": [{"type": "text", "content": text}],
                },
            },
        ],
        *[[] for _ in range(pages - 1)],
    ]
    if include_image:
        (directory / "images").mkdir()
        (directory / image_path).write_bytes(b"image data")
    atomic_write_json(directory / MIDDLE_JSON, middle)
    atomic_write_json(directory / CONTENT_LIST, content)
    atomic_write_json(directory / STRUCTURED_CONTENT, {"pages": middle_pages})
    (directory / "markdown.md").write_text(text, encoding="utf-8")


def test_child_environment_uses_local_configuration(
    runtime: MinerURuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINERU_CONFIG", "/my/config.yaml")
    monkeypatch.setenv("MINERU_MODEL_VLM_SERVER_URL", "https://example.com/v1")
    monkeypatch.setenv("MINERU_LLM_AIDED_FEATURES_TITLE_LEVELING", "true")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")

    isolated = tmp_path / "isolated"
    env = runtime.child_environment(isolated)
    assert env["MINERU_HOME"] == str(isolated)
    assert env["MINERU_MODEL_SOURCE"] == "local"
    assert env["MINERU_MODEL_BASE_DIR"] == str(runtime.model_dir)
    assert env["MINERU_MODEL_ONNX_DEVICE"] == "cpu"
    assert env["MINERU_LLAMA_CPP_BACKEND"] == "cpu"
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert "MINERU_CONFIG" not in env
    assert "MINERU_MODEL_VLM_SERVER_URL" not in env
    assert "MINERU_LLM_AIDED_FEATURES_TITLE_LEVELING" not in env
    assert env["CUDA_VISIBLE_DEVICES"] == "1"


def test_cuda_environment_keeps_native_sampler_without_toolkit(
    runtime: MinerURuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VLLM_USE_FLASHINFER_SAMPLER", "1")
    monkeypatch.setenv("VLLM_NO_USAGE_STATS", "0")
    cuda = replace(runtime, device="cuda", small_backend="torch", vlm_engine="vllm")

    env = cuda.child_environment(tmp_path)
    assert env["VLLM_USE_FLASHINFER_SAMPLER"] == "0"
    assert env["VLLM_NO_USAGE_STATS"] == "1"
    assert env["MINERU_MODEL_VLM_ENGINE"] == "vllm"


def test_parse_key_changes_with_selected_model_manifests(
    runtime: MinerURuntime, source_pdf: Path
) -> None:
    manifest = runtime.model_dir / "MinerU-4_models_onnx" / ".mineru_files.json"
    atomic_write_json(manifest, {"version": 1, "files": {"ocr.onnx": 42}})
    prepared = replace(runtime, model_manifests=runtime.snapshot_model_manifests())
    source_sha256 = hash_file(source_pdf)

    atomic_write_json(manifest, {"version": 1, "files": {"ocr.onnx": 43}})
    updated = replace(runtime, model_manifests=runtime.snapshot_model_manifests())
    assert updated.cache_key(source_sha256) != prepared.cache_key(source_sha256)


def test_published_result_can_be_reused_and_pinned_to_an_old_digest(
    runtime: MinerURuntime,
    source_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invocations: list[Path] = []

    def mock_worker(command: list[str], **_: object) -> None:
        directory = Path(command[-2])
        invocations.append(directory)
        write_result(directory, text=f"revision {len(invocations)}")

    monkeypatch.setattr(mineru_runner, "_run_worker", mock_worker)
    output = tmp_path / "parse"
    source_sha256 = hash_file(source_pdf)

    initial = run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256)
    same = run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256)
    assert same == initial
    assert len(invocations) == 1
    newer = run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256, force=True)
    assert newer.result_sha256 != initial.result_sha256
    assert newer.parse_key == initial.parse_key
    derived = initial.content_list_path.parent / "pdf2html-crops"
    derived.mkdir()
    (derived / "generated.png").write_bytes(b"derived media")
    assert verify_mineru_result(
        output,
        source_sha256=source_sha256,
        parse_key=initial.parse_key,
        result_sha256=initial.result_sha256,
    ) == initial
    assert verify_mineru_result(
        output, source_sha256=source_sha256, parse_key=newer.parse_key
    ) == newer
    assert len(invocations) == 2


@pytest.mark.parametrize(
    ("pages", "include_image", "message"),
    [(2, True, "页码"), (3, False, "媒体引用")],
)
def test_invalid_refresh_preserves_latest_published_result(
    runtime: MinerURuntime,
    source_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pages: int,
    include_image: bool,
    message: str,
) -> None:
    monkeypatch.setattr(
        mineru_runner, "_run_worker", lambda command, **_: write_result(Path(command[-2]))
    )
    output = tmp_path / "parse"
    source_sha256 = hash_file(source_pdf)
    initial = run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256)
    monkeypatch.setattr(
        mineru_runner, "_run_worker",
        lambda command, **_: write_result(
            Path(command[-2]), pages=pages, include_image=include_image
        ),
    )
    with pytest.raises(MinerUError, match=message):
        run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256, force=True)
    assert verify_mineru_result(
        output, source_sha256=source_sha256, parse_key=initial.parse_key
    ) == initial
    assert list((output / "results").iterdir()) == [initial.content_list_path.parent]


def test_force_can_rebuild_corrupt_revision_with_the_same_digest(
    runtime: MinerURuntime,
    source_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mineru_runner, "_run_worker", lambda command, **_: write_result(Path(command[-2]))
    )
    output = tmp_path / "parse"
    source_sha256 = hash_file(source_pdf)
    original = run_mineru(source_pdf, output, runtime=runtime, source_sha256=source_sha256)
    (original.content_list_path.parent / "images" / "page_0_image_0.png").write_bytes(b"changed")
    with pytest.raises(MinerUError, match="摘要"):
        verify_mineru_result(output, source_sha256=source_sha256, parse_key=original.parse_key)
    repaired = run_mineru(
        source_pdf, output, runtime=runtime, source_sha256=source_sha256, force=True
    )
    assert repaired.result_sha256 == original.result_sha256
    assert repaired.content_list_path == original.content_list_path
    assert (repaired.content_list_path.parent / "images/page_0_image_0.png").read_bytes() == (
        b"image data"
    )
