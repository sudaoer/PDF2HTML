from __future__ import annotations

import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Any

from filelock import FileLock
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .util import atomic_write_json, canonical_json_bytes, hash_file, read_json

MINERU_VERSION = "4.3.0"
TIERS = ("flash", "basic", "standard", "advanced")
CONTENT_LIST = "content_list_v2.json"
MIDDLE_JSON = "middle_json.json"
STRUCTURED_CONTENT = "structured_content.json"
RAW_FILES = (CONTENT_LIST, MIDDLE_JSON, STRUCTURED_CONTENT, "markdown.md")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SMALL_MODELS = {"onnx": "MinerU-4_models_onnx", "torch": "MinerU-4_models_torch"}
_VLM_MODEL = "MinerU2.5-Pro-2605-1.2B"
_MODEL_MANIFESTS = (".mineru_complete", ".mineru_files.json")


class MinerUError(RuntimeError):
    """MinerU 的运行环境或解析产物无法使用。"""


def executable_path(name: str) -> Path | None:
    suffix = ".exe" if sys.platform == "win32" else ""
    candidates = [
        Path(sys.prefix) / "Scripts" / f"{name}{suffix}",
        Path(sys.prefix) / "bin" / name,
        Path(sys.prefix) / "Library" / "bin" / f"{name}{suffix}",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def _version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def mineru_version() -> str:
    return _version("mineru")


@dataclass(frozen=True)
class MinerURuntime:
    version: str
    tier: str
    device: str
    small_backend: str
    vlm_engine: str
    model_dir: Path
    gpu_name: str = ""
    packages: tuple[tuple[str, str], ...] = ()
    model_manifests: tuple[tuple[str, str], ...] = ()

    def snapshot_model_manifests(self) -> tuple[tuple[str, str], ...]:
        repositories = [self.model_dir / _SMALL_MODELS[self.small_backend]]
        if self.tier in {"standard", "advanced"}:
            vlm_name = f"{_VLM_MODEL}-GGUF" if self.vlm_engine == "llama-cpp" else _VLM_MODEL
            repositories.append(self.model_dir / vlm_name)
        return tuple(sorted(
            (path.relative_to(self.model_dir).as_posix(), hash_file(path))
            for repository in repositories
            for name in _MODEL_MANIFESTS
            for path in repository.rglob(name)
            if path.is_file()
        ))

    def cache_key(self, source_sha256: str) -> str:
        return _sha256(
            {
                "format": 2,
                "source_sha256": source_sha256,
                "mineru": self.version,
                "tier": self.tier,
                "device": self.device,
                "small_backend": self.small_backend,
                "vlm_engine": self.vlm_engine,
                "packages": dict(self.packages),
                "model_manifests": dict(self.model_manifests),
            }
        )

    def child_environment(self, config_root: Path) -> dict[str, str]:
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.upper().startswith("MINERU_")
        }
        environment.update(
            {
                "MINERU_HOME": str(config_root),
                "MINERU_MODEL_SOURCE": "local",
                "MINERU_MODEL_BASE_DIR": str(self.model_dir),
                "MINERU_MODEL_SMALL_BACKEND": self.small_backend,
                "MINERU_MODEL_VLM_ENGINE": self.vlm_engine,
                "MINERU_DEVICE_MODE": self.device,
                "HF_HUB_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                "PYTHONUNBUFFERED": "1",
            }
        )
        if self.device == "cpu":
            environment["MINERU_MODEL_ONNX_DEVICE"] = "cpu"
            environment["MINERU_LLAMA_CPP_BACKEND"] = "cpu"
        if self.vlm_engine == "lmdeploy":
            environment["MINERU_LMDEPLOY_BACKEND"] = "turbomind"
        if self.vlm_engine == "vllm":
            environment["VLLM_NO_USAGE_STATS"] = "1"
            environment["VLLM_USE_FLASHINFER_SAMPLER"] = "0"
        return environment

    def check_models(self) -> str:
        executable = executable_path("mineru-kit")
        if executable is None:
            raise MinerUError("当前 Pixi 环境缺少 mineru-kit。")
        model_tier = "standard" if self.tier in {"standard", "advanced"} else "basic"
        command = [
            str(executable), "models", "verify", "--tier", model_tier,
            "--small-backend", self.small_backend, "--vlm-engine", self.vlm_engine,
        ]
        with TemporaryDirectory(prefix="pdf2html-mineru-") as config_root:
            result = subprocess.run(  # noqa: S603
                command,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                env=self.child_environment(Path(config_root)),
                check=False,
            )
        output = "\n".join(
            message for stream in (result.stdout, result.stderr) if (message := stream.strip())
        )
        if result.returncode:
            raise MinerUError(f"MinerU 权重校验失败（{self.model_dir}）。\n{output}")
        return output


@dataclass(frozen=True)
class MinerUResult:
    content_list_path: Path
    middle_json_path: Path
    version: str
    tier: str
    parse_key: str
    result_sha256: str
    command: list[str]


def _cuda_device_name(runtime: MinerURuntime) -> str:
    script = (
        "import importlib, sys\n"
        "import torch\n"
        "if not torch.cuda.is_available():\n"
        "    raise RuntimeError('CUDA is unavailable')\n"
        "importlib.import_module(sys.argv[1])\n"
        "print(torch.cuda.get_device_name(0))\n"
    )
    with TemporaryDirectory(prefix="pdf2html-mineru-") as config_root:
        process = subprocess.run(  # noqa: S603
            [sys.executable, "-B", "-c", script, runtime.vlm_engine],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=runtime.child_environment(Path(config_root)),
            check=False,
        )
    if process.returncode:
        raise MinerUError(
            "当前 Pixi 环境无法运行 MinerU CUDA。可使用 `pixi run -e cpu` 运行。\n"
            f"{process.stderr.strip()}"
        )
    return process.stdout.strip().splitlines()[-1]


def prepare_runtime(tier: str) -> MinerURuntime:
    if tier not in TIERS:
        raise MinerUError(f"MinerU 解析档位须为 {'、'.join(TIERS)} 之一。")
    version = mineru_version()
    if version != MINERU_VERSION:
        raise MinerUError(f"当前 MinerU 版本为 {version or '未安装'}，项目需要 {MINERU_VERSION}。")
    device = os.environ.get("PDF2HTML_MINERU_DEVICE", "cuda")
    configured_dir = os.environ.get("PDF2HTML_MINERU_MODEL_DIR")
    model_dir = (
        Path(configured_dir).expanduser().resolve()
        if configured_dir
        else Path.home() / ".mineru" / "models"
    )
    packages = ["docvortex", "pypdfium2"]
    if device == "cpu":
        backend, engine = "onnx", "llama-cpp"
        packages += [
            "onnxruntime-directml" if sys.platform == "win32" else "onnxruntime",
            "mineru-llama-cpp",
        ]
    elif device == "cuda" and sys.platform in {"linux", "win32"}:
        backend = "torch"
        engine = "lmdeploy" if sys.platform == "win32" else "vllm"
        packages += ["torch", "torchvision", "transformers", "mineru-vl-utils", engine]
    else:
        raise MinerUError("PDF2HTML_MINERU_DEVICE 须选择 cpu 或当前平台支持的 cuda。")
    runtime = MinerURuntime(
        version=version,
        tier=tier,
        device=device,
        small_backend=backend,
        vlm_engine=engine,
        model_dir=model_dir,
        packages=tuple((package, _version(package)) for package in packages),
    )
    return replace(
        runtime,
        gpu_name=_cuda_device_name(runtime) if device == "cuda" else "",
        model_manifests=runtime.snapshot_model_manifests(),
    )


def _sha256(value: Any) -> str:
    return sha256(canonical_json_bytes(value)).hexdigest()


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


class _ImagePaths(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.paths: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            self.paths.update(value for name, value in attrs if name == "src" and value)


def _asset_references(value: Any) -> set[str]:
    if isinstance(value, list):
        return {path for item in value for path in _asset_references(item)}
    if not isinstance(value, dict):
        return set()
    paths: set[str] = set()
    for key in ("image_path", "img_path"):
        if isinstance(path := value.get(key), str) and path:
            paths.add(path)
    if (
        isinstance(source := value.get("image_source"), dict)
        and isinstance(path := source.get("path"), str)
        and path
    ):
        paths.add(path)
    markup = value.get("html")
    if value.get("type") in ("image_body", "table_body", "chart_body"):
        markup = value.get("content")
    if isinstance(markup, str) and "<" in markup:
        parser = _ImagePaths()
        parser.feed(markup)
        paths.update(parser.paths)
    for child in value.values():
        if isinstance(child, (dict, list)):
            paths.update(_asset_references(child))
    return paths


def _regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _result_files(directory: Path) -> dict[str, str]:
    paths = [directory / name for name in RAW_FILES]
    assets = directory / "images"
    if assets.exists() or assets.is_symlink():
        if not assets.is_dir() or assets.is_symlink() or assets.is_junction():
            raise MinerUError(f"MinerU 媒体目录无效：{assets}")
        for entry in sorted(assets.rglob("*")):
            if entry.is_symlink() or entry.is_junction():
                raise MinerUError(f"MinerU 媒体目录内含链接：{entry}")
            if not entry.is_dir():
                if entry.stat().st_size <= 0:
                    raise MinerUError(f"MinerU 媒体文件为空：{entry}")
                paths.append(entry)
    for path in paths:
        if not _regular_file(path):
            raise MinerUError(f"MinerU 产物缺失或不是普通文件：{path}")
    return {path.relative_to(directory).as_posix(): hash_file(path) for path in paths}


def _page_indices(pages: Any) -> list[int]:
    if not isinstance(pages, list) or any(
        not isinstance(page, dict)
        or type(page.get("page_idx")) is not int
        for page in pages
    ):
        raise MinerUError("MinerU 产物页码字段无效。")
    return [page["page_idx"] for page in pages]


def _validate_result(
    directory: Path, *, version: str, tier: str, page_count: int, files: dict[str, str]
) -> None:
    middle = read_json(directory / MIDDLE_JSON)
    content = read_json(directory / CONTENT_LIST)
    structured = read_json(directory / STRUCTURED_CONTENT)
    if (
        not isinstance(middle, dict)
        or middle.get("schema") != "docvortex.middle"
        or middle.get("schema_version") != "2.0"
        or middle.get("is_full_document") is not True
    ):
        raise MinerUError("MinerU Middle JSON 必须是 docvortex.middle 2.0 整篇文档。")
    meta = middle.get("metadata")
    producer = meta.get("producer") if isinstance(meta, dict) else None
    if (
        not isinstance(meta, dict)
        or meta.get("file_suffix") != "pdf"
        or not isinstance(producer, dict)
        or producer.get("name") != "mineru"
        or producer.get("version") != version
    ):
        raise MinerUError("MinerU Middle JSON 的来源与解析版本不一致。")
    extensions = middle.get("extensions")
    engine = extensions.get("mineru") if isinstance(extensions, dict) else None
    geometry = extensions.get("docvortex_layout") if isinstance(extensions, dict) else None
    if not isinstance(engine, dict) or engine.get("tier") != tier:
        raise MinerUError("MinerU 产物的实际解析档位与请求不一致。")
    if not isinstance(geometry, dict) or geometry.get("version") != 1:
        raise MinerUError("MinerU 产物缺少 PDF 页面几何信息。")
    if (
        page_count < 1
        or not isinstance(content, list)
        or len(content) != page_count
        or not all(isinstance(page, list) for page in content)
        or not isinstance(structured, dict)
    ):
        raise MinerUError("MinerU 产物的页码与原 PDF 不一致。")
    expected = list(range(page_count))
    if (
        _page_indices(middle.get("pages")) != expected
        or _page_indices(geometry.get("pages")) != expected
        or _page_indices(structured.get("pages")) != expected
    ):
        raise MinerUError("MinerU 产物的页码与原 PDF 不一致。")
    for path in sorted(_asset_references(middle) | _asset_references(content)):
        parts = PurePosixPath(path)
        if (
            parts.is_absolute()
            or PureWindowsPath(path).drive
            or "\\" in path
            or ".." in parts.parts
            or not parts.parts
            or parts.parts[0] != "images"
            or path not in files
        ):
            raise MinerUError(f"MinerU 媒体引用无效或文件缺失：{path}")


def verify_mineru_result(
    output_dir: Path,
    *,
    source_sha256: str,
    parse_key: str,
    result_sha256: str | None = None,
) -> MinerUResult:
    """校验已发布的 MinerU 原始文件与完整性清单。"""
    try:
        if result_sha256 is None:
            pointer = read_json(output_dir / "current.json")
            result_sha256 = pointer.get("result_sha256") if isinstance(pointer, dict) else None
        if not isinstance(result_sha256, str) or not _is_digest(result_sha256):
            raise MinerUError("MinerU 结果摘要无效。")
        directory = output_dir / "results" / result_sha256
        if directory.is_symlink() or directory.is_junction():
            raise MinerUError("MinerU 结果目录不可为链接。")
        receipt = read_json(directory / "result.json")
        if (
            not isinstance(receipt, dict)
            or receipt.get("source_sha256") != source_sha256
            or receipt.get("parse_key") != parse_key
            or receipt.get("result_sha256") != result_sha256
            or receipt.get("version") != MINERU_VERSION
            or receipt.get("tier") not in TIERS
            or type(receipt.get("page_count")) is not int
        ):
            raise MinerUError("MinerU 结果清单与当前源文件或解析配置不一致。")
        files = _result_files(directory)
        if files != receipt.get("files") or _sha256(files) != result_sha256:
            raise MinerUError(f"MinerU 原始解析文件的摘要不一致：{directory}")
        _validate_result(
            directory,
            version=receipt["version"],
            tier=receipt["tier"],
            page_count=receipt["page_count"],
            files=files,
        )
        command = receipt.get("command", [])
        if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command):
            raise MinerUError("MinerU 结果清单的运行命令无效。")
        return MinerUResult(
            content_list_path=directory / CONTENT_LIST,
            middle_json_path=directory / MIDDLE_JSON,
            version=receipt["version"],
            tier=receipt["tier"],
            parse_key=parse_key,
            result_sha256=result_sha256,
            command=command,
        )
    except (OSError, ValueError) as error:
        raise MinerUError(f"无法校验 MinerU 结果 {output_dir}：{error}") from error


def _run_worker(command: list[str], *, environment: dict[str, str], log_path: Path) -> None:
    with (
        log_path.open("w", encoding="utf-8", newline="\n", buffering=1) as log,
        subprocess.Popen(  # noqa: S603
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
        ) as process,
    ):
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
        code = process.wait()
    if code:
        raise MinerUError(f"MinerU 解析失败，退出码为 {code}。日志位于 {log_path}。")


def run_mineru(
    source_pdf: Path,
    output_dir: Path,
    *,
    runtime: MinerURuntime,
    source_sha256: str,
    force: bool = False,
) -> MinerUResult:
    """解析工作副本，并在整套结果通过校验后发布。"""
    if not _is_digest(source_sha256) or hash_file(source_pdf) != source_sha256:
        raise MinerUError("PDF 工作副本与记录的 SHA-256 不一致。")
    parse_key = runtime.cache_key(source_sha256)
    output_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(output_dir / ".parse.lock"):
        current = output_dir / "current.json"
        if current.is_file() and not force:
            return verify_mineru_result(
                output_dir, source_sha256=source_sha256, parse_key=parse_key
            )
        try:
            with source_pdf.open("rb") as stream:
                page_count = len(PdfReader(stream, strict=False).pages)
        except (OSError, PdfReadError) as error:
            raise MinerUError(f"无法读取 PDF 页面：{error}") from error
        runtime.check_models()
        if runtime.snapshot_model_manifests() != runtime.model_manifests:
            raise MinerUError("MinerU 模型清单已变化，请重新启动解析。")
        logs_dir = output_dir / "logs"
        logs_dir.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix=".parse-", dir=output_dir) as temporary:
            scratch = Path(temporary)
            staging = scratch / "result"
            staging.mkdir()
            log_path = logs_dir / f"{scratch.name.removeprefix('.parse-')}.log"
            command = [
                sys.executable, "-B", "-m", "pdf2html.mineru_worker",
                str(source_pdf.resolve()), str(staging.resolve()), runtime.tier,
            ]
            _run_worker(
                command,
                environment=runtime.child_environment(scratch / "mineru-home"),
                log_path=log_path,
            )
            if hash_file(source_pdf) != source_sha256:
                raise MinerUError("PDF 工作副本在 MinerU 解析期间发生变化。")
            if runtime.snapshot_model_manifests() != runtime.model_manifests:
                raise MinerUError("MinerU 模型清单在解析期间发生变化，请重新启动解析。")
            files = _result_files(staging)
            _validate_result(
                staging, version=runtime.version, tier=runtime.tier,
                page_count=page_count, files=files,
            )
            result_sha256 = _sha256(files)
            atomic_write_json(
                staging / "result.json",
                {
                    "version": runtime.version,
                    "tier": runtime.tier,
                    "source_sha256": source_sha256,
                    "parse_key": parse_key,
                    "result_sha256": result_sha256,
                    "page_count": page_count,
                    "model_manifests": dict(runtime.model_manifests),
                    "files": files,
                    "command": command,
                },
            )
            revision = output_dir / "results" / result_sha256
            revision.parent.mkdir(exist_ok=True)
            if revision.exists() or revision.is_symlink():
                try:
                    verify_mineru_result(
                        output_dir, source_sha256=source_sha256,
                        parse_key=parse_key, result_sha256=result_sha256,
                    )
                except MinerUError:
                    revision.rename(logs_dir / f"corrupt-{scratch.name}")
            if not revision.exists():
                staging.rename(revision)
            atomic_write_json(current, {"result_sha256": result_sha256})
        return verify_mineru_result(
            output_dir, source_sha256=source_sha256, parse_key=parse_key
        )
