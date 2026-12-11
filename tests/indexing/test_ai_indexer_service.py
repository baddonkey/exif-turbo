"""Tests for AiIndexerService — mocks open_clip so torch is not required."""
from __future__ import annotations

import builtins
from contextlib import nullcontext
import gzip
from io import BytesIO
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import List
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from exif_turbo.data.ai_vector_backend import AiVectorBackend
from exif_turbo.indexing.ai_indexer_service import AiIndexerService
from exif_turbo.models.ai_model_profile import (
    AiModelProfile,
    DEFAULT_AI_MODEL_PROFILE,
    LEGACY_OPENAI_CLIP_PROFILE,
)
from exif_turbo.utils.preview_cache import preview_cache_name_from_stamp, preview_cache_path, preview_dir
from exif_turbo.utils.thumb_crypto import ThumbCrypto


# ── helpers / fixtures ────────────────────────────────────────────────────────

def _fake_vec() -> np.ndarray:
    v = np.ones(512, dtype=np.float32)
    return v / np.linalg.norm(v)


def _fake_image_vectors(batch):  # type: ignore[no-untyped-def]
    import torch

    return torch.from_numpy(
        np.stack([_fake_vec() for _ in range(int(batch.shape[0]))])
    ).float()


def _make_repo(
    tmp_path: Path,
    profile: AiModelProfile = DEFAULT_AI_MODEL_PROFILE,
) -> AiVectorBackend:
    repo = MagicMock(spec=AiVectorBackend)
    repo.profile = profile
    repo.dimension = profile.dimension
    repo.storage_dir = tmp_path
    views: dict[str, dict[str, np.ndarray]] = {}

    def add_images(
        embeddings: np.ndarray,
        paths: list[str],
        *,
        view_ids: list[str] | None = None,
    ) -> None:
        vectors = np.atleast_2d(embeddings)
        ids = view_ids if view_ids is not None else ["full"] * len(paths)
        for path, view_id, vector in zip(paths, ids, vectors, strict=True):
            views.setdefault(path, {})[view_id] = vector.copy()

    repo.get_indexed_paths.side_effect = lambda: set(views)
    repo.get_view_vectors.side_effect = lambda path: views.get(path, {})
    repo.add_images.side_effect = add_images
    return repo


def _write_jpeg(path: Path, size: tuple[int, int]) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=(64, 96, 128)).save(path, "JPEG")


class _FakeTensor:
    def __init__(self, array: np.ndarray) -> None:
        self._array = array

    def float(self) -> "_FakeTensor":
        return self

    def numpy(self) -> np.ndarray:
        return self._array


def _patch_clip(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Patch open_clip and torch so no GPU/download is needed."""
    import torch  # only used for tensor mocking

    # Fake model
    fake_model = MagicMock()
    fake_vecs = torch.from_numpy(
        np.stack([_fake_vec() for _ in range(32)])
    ).float()
    fake_model.encode_image.return_value = fake_vecs

    # Fake preprocess: return a dummy tensor for any image
    fake_preprocess = MagicMock(return_value=torch.zeros(3, 224, 224))

    # Fake open_clip module
    fake_open_clip = MagicMock()
    fake_open_clip.create_model_and_transforms.return_value = (
        fake_model,
        MagicMock(),
        fake_preprocess,
    )

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service.open_clip",
        fake_open_clip,
        raising=False,
    )

    # Pre-load the model on the service so _ensure_model_loaded is a no-op
    return fake_model


# ── basic indexing ────────────────────────────────────────────────────────────

def test_ai_indexer_service_build_index_vectorises_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    sample_dir = Path(__file__).parents[1] / "sample-data" / "computer"
    image_files = list(sample_dir.glob("*.jpg"))[:2]
    if not image_files:
        pytest.skip("No sample images available")

    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)

    # Patch torch + open_clip so no model download happens.
    import torch

    fake_model = MagicMock()
    fake_model.encode_image.side_effect = _fake_image_vectors
    fake_preprocess = MagicMock(return_value=torch.zeros(3, 224, 224))
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        fake_preprocess,
    )

    # Act
    indexed, errors = service.build_index([str(p) for p in image_files])

    # Assert
    assert indexed == len(image_files)
    assert errors == 0
    assert repo.get_indexed_paths() == {str(p) for p in image_files}
    assert all(len(repo.get_view_vectors(str(path))) == 5 for path in image_files)


def test_ai_indexer_service_build_index_skips_already_indexed(
    tmp_path: Path,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path)
    repo.add_images(_fake_vec().reshape(1, -1), ["/photos/a.jpg"])

    service = AiIndexerService(repo)
    # _model is None → build_index would call _ensure_model_loaded if there were
    # pending images.  Since a.jpg is already indexed, it must return (0, 0)
    # without touching the model at all.

    # Act
    indexed, errors = service.build_index(["/photos/a.jpg"])

    # Assert
    assert indexed == 0
    assert errors == 0
    assert service._model is None  # model was never loaded


def test_ai_indexer_service_build_index_empty_list_returns_zero(
    tmp_path: Path,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)

    # Act
    indexed, errors = service.build_index([])

    # Assert
    assert (indexed, errors) == (0, 0)


@pytest.mark.parametrize(
    ("encrypted", "key"),
    [(False, ""), (True, "secret")],
)
def test_ai_indexer_service_build_index_prefers_cached_preview_when_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    encrypted: bool,
    key: str,
) -> None:
    # Arrange
    import torch

    repo = _make_repo(tmp_path)
    cache_dir = tmp_path / "thumbs"
    source_path = tmp_path / "photos" / "source.jpg"
    _write_jpeg(source_path, (40, 25))

    preview_path = preview_cache_path(str(source_path), cache_dir)
    preview_path.parent.mkdir(parents=True, exist_ok=True)

    preview_bytes = BytesIO()
    _write_jpeg(tmp_path / "preview-source.jpg", (9, 5))
    with open(tmp_path / "preview-source.jpg", "rb") as stream:
        preview_bytes.write(stream.read())
    if encrypted:
        crypto = ThumbCrypto(key, cache_dir)
        preview_path.with_suffix(".jpg.enc").write_bytes(
            crypto.encrypt(preview_bytes.getvalue())
        )
    else:
        preview_path.write_bytes(preview_bytes.getvalue())

    seen_sizes: list[tuple[int, int]] = []

    def _fake_preprocess(img):  # type: ignore[no-untyped-def]
        seen_sizes.append(img.size)
        return torch.zeros(3, 224, 224)

    fake_model = MagicMock()
    fake_model.encode_image.side_effect = _fake_image_vectors

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        _fake_preprocess,
    )

    service = AiIndexerService(
        repo,
        preview_cache_dir=cache_dir,
        preview_cache_key=key,
    )

    # Act
    indexed, errors = service.build_index([str(source_path)])

    # Assert
    assert (indexed, errors) == (1, 0)
    assert seen_sizes == [(9, 5), (6, 4), (6, 4), (6, 4), (6, 4)]


def test_ai_indexer_service_build_index_uses_db_stamp_to_load_cached_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import torch

    repo = _make_repo(tmp_path)
    cache_dir = tmp_path / "thumbs"
    source_path = tmp_path / "photos" / "source.jpg"
    _write_jpeg(source_path, (40, 25))

    stamp = (123.0, 456)
    preview_name = preview_cache_name_from_stamp(str(source_path), stamp[0], stamp[1])
    preview_path = preview_dir(cache_dir) / preview_name
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    _write_jpeg(preview_path, (9, 5))
    source_path.unlink()

    seen_sizes: list[tuple[int, int]] = []

    def _fake_preprocess(img):  # type: ignore[no-untyped-def]
        seen_sizes.append(img.size)
        return torch.zeros(3, 224, 224)

    fake_model = MagicMock()
    fake_model.encode_image.side_effect = _fake_image_vectors

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        _fake_preprocess,
    )

    service = AiIndexerService(repo, preview_cache_dir=cache_dir)

    # Act
    indexed, errors = service.build_index([str(source_path)], stamps={str(source_path): stamp})

    # Assert
    assert (indexed, errors) == (1, 0)
    assert seen_sizes == [(9, 5), (6, 4), (6, 4), (6, 4), (6, 4)]


def test_ai_indexer_service_build_index_falls_back_to_original_when_preview_is_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import torch

    repo = _make_repo(tmp_path)
    cache_dir = tmp_path / "thumbs"
    source_path = tmp_path / "photos" / "source.jpg"
    _write_jpeg(source_path, (40, 25))

    preview_path = preview_cache_path(str(source_path), cache_dir)
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    preview_path.write_bytes(b"not-a-jpeg")

    seen_sizes: list[tuple[int, int]] = []

    def _fake_preprocess(img):  # type: ignore[no-untyped-def]
        seen_sizes.append(img.size)
        return torch.zeros(3, 224, 224)

    fake_model = MagicMock()
    fake_model.encode_image.side_effect = _fake_image_vectors

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        _fake_preprocess,
    )

    service = AiIndexerService(repo, preview_cache_dir=cache_dir)

    # Act
    indexed, errors = service.build_index([str(source_path)])

    # Assert
    assert (indexed, errors) == (1, 0)
    assert seen_sizes == [(40, 25), (28, 18), (28, 18), (28, 18), (28, 18)]


@pytest.mark.parametrize("name", ["IMG_0001.CR2", "clip.mov"])
def test_ai_indexer_service_build_index_renders_raw_and_video_without_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    # Arrange
    import torch
    from PIL import Image

    source_path = tmp_path / "photos" / name
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(b"not decodable by Pillow")
    rendered: list[str] = []

    def _fake_render(path: str, _edge: int) -> Image.Image:
        rendered.append(path)
        return Image.new("RGB", (30, 20))

    seen_sizes: list[tuple[int, int]] = []

    def _fake_preprocess(img):  # type: ignore[no-untyped-def]
        seen_sizes.append(img.size)
        return torch.zeros(3, 224, 224)

    fake_model = MagicMock()
    fake_model.encode_image.side_effect = _fake_image_vectors
    monkeypatch.setattr("exif_turbo.utils.preview_render.render_preview", _fake_render)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_model", fake_model)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_preprocess", _fake_preprocess)
    service = AiIndexerService(_make_repo(tmp_path), preview_cache_dir=tmp_path / "thumbs")

    # Act
    indexed, errors = service.build_index([str(source_path)])

    # Assert
    assert (indexed, errors) == (1, 0)
    assert rendered == [str(source_path)]
    assert seen_sizes[0] == (30, 20)


# ── cancel ────────────────────────────────────────────────────────────────────

def test_ai_indexer_service_build_index_stops_on_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import torch

    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    fake_model = MagicMock()
    fake_model.encode_image.return_value = torch.from_numpy(
        np.stack([_fake_vec() for _ in range(32)])
    ).float()
    service._model = fake_model
    service._preprocess = MagicMock(return_value=torch.zeros(3, 224, 224))

    paths = [f"/photos/img_{i:04d}.jpg" for i in range(100)]
    # Pretend all files exist by patching PIL.Image.open
    fake_pil = MagicMock()
    fake_pil.return_value.__enter__ = lambda s: s
    fake_pil.return_value.convert.return_value = MagicMock()
    monkeypatch.setattr("PIL.Image.open", fake_pil, raising=False)

    call_count = [0]

    def _cancel_after_one_batch() -> bool:
        call_count[0] += 1
        return call_count[0] > 1  # cancel after first batch

    # Act
    indexed, errors = service.build_index(
        paths,
        cancel_check=_cancel_after_one_batch,
    )

    # Assert — only one batch (≤32) was processed, not all 100
    assert indexed <= 32


# ── progress callback ─────────────────────────────────────────────────────────

def test_ai_indexer_service_build_index_calls_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import torch

    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    fake_model = MagicMock()
    fake_model.encode_image.return_value = torch.from_numpy(
        np.stack([_fake_vec() for _ in range(5)])
    ).float()
    service._model = fake_model
    service._preprocess = MagicMock(return_value=torch.zeros(3, 224, 224))

    paths = [f"/photos/img_{i:04d}.jpg" for i in range(5)]
    monkeypatch.setattr("PIL.Image.open", MagicMock(return_value=MagicMock()), raising=False)

    progress_calls: List[tuple] = []

    # Act
    service.build_index(paths, on_progress=lambda d, t, p: progress_calls.append((d, t, p)))

    # Assert — at least one progress call was made
    assert len(progress_calls) >= 1
    # Last call should report total == total paths
    last_done, last_total, _ = progress_calls[-1]
    assert last_total == len(paths)


def test_ai_indexer_service_encode_text_downloads_bpe_vocab_into_repo_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path, LEGACY_OPENAI_CLIP_PROFILE)
    service = AiIndexerService(repo, profile=LEGACY_OPENAI_CLIP_PROFILE)

    fake_tokenizer = MagicMock(return_value="TOKENS")
    fake_open_clip = SimpleNamespace(
        get_tokenizer=MagicMock(return_value=fake_tokenizer),
    )
    fake_torch = SimpleNamespace(no_grad=nullcontext)
    fake_model = MagicMock()
    fake_model.encode_text.return_value = _FakeTensor(_fake_vec().reshape(1, -1))

    monkeypatch.setitem(sys.modules, "open_clip", fake_open_clip)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        MagicMock(),
    )

    class _FakeResponse:
        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

        def read(self) -> bytes:
            return b"fake-bpe-data"

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service.urllib.request.urlopen",
        lambda request, timeout=60: _FakeResponse(),
    )

    # Act
    vector = service.encode_text("forest trail")

    # Assert
    assert np.allclose(vector, _fake_vec())
    fake_open_clip.get_tokenizer.assert_called_once_with(
        "ViT-B-32",
        cache_dir=str(tmp_path / "open_clip"),
    )


def test_ai_indexer_service_encode_texts_batches_and_normalizes_float32(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    service._model = MagicMock()
    service._tokenizer = MagicMock(side_effect=lambda texts: texts)
    encoded_batches = [
        np.full((2, 512), 2.0, dtype=np.float64),
        np.full((1, 512), 3.0, dtype=np.float64),
    ]
    service._model.encode_text.side_effect = [
        _FakeTensor(batch) for batch in encoded_batches
    ]
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(no_grad=nullcontext))

    # Act
    vectors = service.encode_texts(["one", "two", "three"], batch_size=2)

    # Assert
    assert vectors.shape == (3, 512)
    assert vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors, axis=1), np.ones(3))
    assert service._tokenizer.call_count == 2


def test_ai_indexer_service_encode_text_moves_gpu_model_back_to_cpu(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    service._model = MagicMock()
    service._model.encode_text.return_value = _FakeTensor(_fake_vec().reshape(1, -1))
    service._tokenizer = MagicMock(side_effect=lambda texts: texts)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(no_grad=nullcontext))
    monkeypatch.setattr(
        "exif_turbo.utils.ai_device.is_gpu_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "exif_turbo.utils.ai_device.resolve_device",
        lambda: SimpleNamespace(type="cuda"),
    )

    # Act
    vector = service.encode_text("forest")

    # Assert
    assert np.allclose(vector, _fake_vec())
    service._model.to.assert_called_with("cpu")


def test_ai_indexer_service_encode_text_reuses_tokenizer_across_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    repo = _make_repo(tmp_path)
    first_service = AiIndexerService(repo)
    second_service = AiIndexerService(repo)
    fake_model = MagicMock()
    fake_model.encode_text.return_value = _FakeTensor(_fake_vec().reshape(1, -1))
    fake_tokenizer = MagicMock(return_value="TOKENS")
    offline_values: list[str | None] = []

    def _get_tokenizer(*args, **kwargs):  # type: ignore[no-untyped-def]
        offline_values.append(os.environ.get("HF_HUB_OFFLINE"))
        return fake_tokenizer

    fake_open_clip = SimpleNamespace(
        get_tokenizer=MagicMock(side_effect=_get_tokenizer),
    )
    monkeypatch.setitem(sys.modules, "open_clip", fake_open_clip)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(no_grad=nullcontext))
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        fake_model,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        MagicMock(),
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_tokenizer",
        None,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_tokenizer_profile_identifier",
        None,
    )

    # Act
    first_service.encode_text("forest")
    second_service.encode_text("mountain")

    # Assert
    fake_open_clip.get_tokenizer.assert_called_once_with(
        DEFAULT_AI_MODEL_PROFILE.model_ref,
        cache_dir=str(tmp_path / "open_clip"),
    )
    assert offline_values == ["1"]
    assert "HF_HUB_OFFLINE" not in os.environ


def test_ai_indexer_service_offline_tokenizer_without_vocab_falls_back_online(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    unk_id = 3

    def _hf_tokenizer(vocab_ids: list[int]):  # type: ignore[no-untyped-def]
        hf = MagicMock(return_value={"input_ids": vocab_ids})
        hf.unk_token_id = unk_id
        return SimpleNamespace(tokenizer=hf)

    empty_vocab = _hf_tokenizer([unk_id, unk_id, unk_id])
    full_vocab = _hf_tokenizer([10, 11, 12])
    offline_values: list[str | None] = []

    def _get_tokenizer(*args, **kwargs):  # type: ignore[no-untyped-def]
        offline = os.environ.get("HF_HUB_OFFLINE")
        offline_values.append(offline)
        return empty_vocab if offline == "1" else full_vocab

    fake_open_clip = SimpleNamespace(get_tokenizer=MagicMock(side_effect=_get_tokenizer))
    monkeypatch.setitem(sys.modules, "open_clip", fake_open_clip)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_tokenizer", None)
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_tokenizer_profile_identifier",
        None,
    )

    # Act
    tokenizer = service._get_tokenizer()

    # Assert
    assert tokenizer is full_vocab
    assert offline_values == ["1", None]


def test_ai_indexer_service_missing_fast_tokenizer_vocab_retries_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import XLMRobertaTokenizerFast

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    backend = Tokenizer(WordLevel({
        "<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3,
        "dog": 4, "car": 5, "house": 6, "bottle": 7,
    }, unk_token="<unk>"))
    backend.pre_tokenizer = Whitespace()
    complete_tokenizer = XLMRobertaTokenizerFast(tokenizer_object=backend)
    offline_values: list[str | None] = []

    def get_tokenizer(*args: object, **kwargs: object) -> SimpleNamespace:
        offline = os.environ.get("HF_HUB_OFFLINE")
        offline_values.append(offline)
        if offline == "1":
            # Real Transformers failure when neither tokenizer.json nor vocab exists.
            return SimpleNamespace(tokenizer=XLMRobertaTokenizerFast())
        return SimpleNamespace(tokenizer=complete_tokenizer)

    monkeypatch.setitem(sys.modules, "open_clip", SimpleNamespace(get_tokenizer=get_tokenizer))
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_tokenizer", None)
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_tokenizer_profile_identifier", None,
    )
    service = AiIndexerService(_make_repo(tmp_path))

    # Act
    tokenizer = service._get_tokenizer()

    # Assert
    assert offline_values == ["1", None]
    assert tokenizer.tokenizer("bottle", add_special_tokens=False)["input_ids"] == [7]
    assert AiIndexerService(_make_repo(tmp_path))._get_tokenizer() is tokenizer
    assert offline_values == ["1", None]


def test_ai_indexer_service_unrelated_tokenizer_attribute_error_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    error = AttributeError("Unexpected tokenizer attribute", name="missing_method", obj=None)
    factory = MagicMock(side_effect=error)
    monkeypatch.setitem(sys.modules, "open_clip", SimpleNamespace(get_tokenizer=factory))
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_tokenizer", None)
    service = AiIndexerService(_make_repo(tmp_path))

    # Act / Assert
    with pytest.raises(AttributeError, match="Unexpected tokenizer attribute") as caught:
        service._get_tokenizer()
    assert caught.value is error
    assert factory.call_count == 1


def test_ai_indexer_service_model_cache_miss_restores_online_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import huggingface_hub.constants as hf_constants
    import transformers.utils.hub as transformers_hub
    from exif_turbo.indexing.ai_indexer_service import _reset_huggingface_sessions

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    monkeypatch.setattr(hf_constants, "HF_HUB_OFFLINE", False)
    monkeypatch.setattr(transformers_hub, "_is_offline_mode", False)
    _reset_huggingface_sessions()
    service = AiIndexerService(_make_repo(tmp_path))
    model, preprocess = MagicMock(), MagicMock()
    modes: list[bool] = []

    def create_model(*args: object, **kwargs: object) -> tuple[MagicMock, MagicMock, MagicMock]:
        offline = hf_constants.HF_HUB_OFFLINE
        modes.append(offline)
        assert transformers_hub.is_offline_mode() == offline
        if offline:
            raise RuntimeError("Model is not cached")
        return model, MagicMock(), preprocess

    monkeypatch.setitem(
        sys.modules, "open_clip",
        SimpleNamespace(create_model_and_transforms=create_model),
    )
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_model", None)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_preprocess", None)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_profile_identifier", None)

    # Act
    try:
        service._ensure_model_loaded()
    finally:
        _reset_huggingface_sessions()

    # Assert
    assert modes == [True, False]
    assert service._model is model
    assert service._preprocess is preprocess
    assert "HF_HUB_OFFLINE" not in os.environ


@pytest.mark.parametrize("offline_variable", ["HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"])
def test_huggingface_offline_error_preserves_explicit_offline_mode(
    monkeypatch: pytest.MonkeyPatch, offline_variable: str,
) -> None:
    # Arrange
    import huggingface_hub.constants as hf_constants
    import transformers.utils.hub as transformers_hub
    from exif_turbo.indexing.ai_indexer_service import _reset_huggingface_sessions
    from exif_turbo.indexing.ai_indexer_service import _huggingface_offline

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    monkeypatch.setenv(offline_variable, "1")
    monkeypatch.setattr(hf_constants, "HF_HUB_OFFLINE", True)
    monkeypatch.setattr(transformers_hub, "_is_offline_mode", True)
    _reset_huggingface_sessions()

    # Act
    try:
        with pytest.raises(RuntimeError, match="cache miss"), _huggingface_offline():
            raise RuntimeError("cache miss")

        # Assert
        assert hf_constants.HF_HUB_OFFLINE
        assert transformers_hub.is_offline_mode()
        assert os.environ[offline_variable] == "1"
        if offline_variable != "HF_HUB_OFFLINE":
            assert "HF_HUB_OFFLINE" not in os.environ
    finally:
        _reset_huggingface_sessions()


def test_huggingface_offline_blocks_hub_http_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import huggingface_hub.constants as hf_constants
    from huggingface_hub.errors import OfflineModeIsEnabled
    from huggingface_hub.utils import get_session
    from exif_turbo.indexing.ai_indexer_service import _huggingface_offline

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.setattr(hf_constants, "HF_HUB_OFFLINE", False)

    # Act / Assert
    with _huggingface_offline(), pytest.raises(OfflineModeIsEnabled):
        get_session().get("https://example.invalid")


def test_ai_indexer_service_model_load_uses_repo_storage_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)

    fake_model = MagicMock()
    fake_model.eval = MagicMock()
    fake_preprocess = MagicMock()
    offline_values: list[str | None] = []

    def _create_model(*args, **kwargs):  # type: ignore[no-untyped-def]
        offline_values.append(os.environ.get("HF_HUB_OFFLINE"))
        return fake_model, MagicMock(), fake_preprocess

    fake_open_clip = SimpleNamespace(
        create_model_and_transforms=MagicMock(side_effect=_create_model)
    )

    monkeypatch.setitem(sys.modules, "open_clip", fake_open_clip)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        None,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        None,
    )
    (tmp_path / "open_clip").mkdir(parents=True, exist_ok=True)
    (tmp_path / "open_clip" / "bpe_simple_vocab_16e6.txt.gz").write_bytes(
        b"fake-bpe-data"
    )

    # Act
    service._ensure_model_loaded()

    # Assert
    assert fake_open_clip.create_model_and_transforms.call_args.kwargs["cache_dir"] == str(
        tmp_path / "open_clip"
    )
    assert offline_values == ["1"]
    assert "HF_HUB_OFFLINE" not in os.environ


def test_ai_indexer_service_model_load_routes_global_hf_cache_to_app_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    import huggingface_hub.constants as hf_constants

    repo = _make_repo(tmp_path)
    service = AiIndexerService(repo)
    original_cache = hf_constants.HF_HUB_CACHE
    seen_caches: list[str] = []

    def _create_model(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen_caches.append(hf_constants.HF_HUB_CACHE)
        return MagicMock(), MagicMock(), MagicMock()

    fake_open_clip = SimpleNamespace(
        create_model_and_transforms=MagicMock(side_effect=_create_model)
    )
    monkeypatch.setitem(sys.modules, "open_clip", fake_open_clip)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_model", None)
    monkeypatch.setattr("exif_turbo.indexing.ai_indexer_service._cached_preprocess", None)

    # Act
    service._ensure_model_loaded()

    # Assert
    assert seen_caches == [str(tmp_path / "open_clip")]
    assert hf_constants.HF_HUB_CACHE == original_cache


def test_ai_indexer_service_model_load_imports_open_clip_with_user_bpe_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    repo = _make_repo(tmp_path, LEGACY_OPENAI_CLIP_PROFILE)
    service = AiIndexerService(repo, profile=LEGACY_OPENAI_CLIP_PROFILE)

    fake_model = MagicMock()
    fake_model.eval = MagicMock()
    fake_preprocess = MagicMock()
    fake_open_clip = SimpleNamespace(
        create_model_and_transforms=MagicMock(
            return_value=(fake_model, MagicMock(), fake_preprocess)
        )
    )
    bpe_payload = gzip.compress(b"#version: 0.2\na b\n")
    missing_bpe_path = (
        tmp_path
        / "frozen-app"
        / "_internal"
        / "open_clip"
        / "bpe_simple_vocab_16e6.txt.gz"
    )

    class _FakeResponse:
        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

        def read(self) -> bytes:
            return bpe_payload

    original_import = builtins.__import__

    def _fake_import(
        name: str,
        globals=None,
        locals=None,
        fromlist=(),
        level: int = 0,
    ):
        if name == "open_clip":
            with gzip.open(missing_bpe_path, "rb") as stream:
                assert stream.read() == b"#version: 0.2\na b\n"
            return fake_open_clip
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service.urllib.request.urlopen",
        lambda request, timeout=60: _FakeResponse(),
    )
    monkeypatch.setattr(
        "builtins.__import__",
        _fake_import,
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_model",
        None,
    )
    monkeypatch.setattr(
        "exif_turbo.indexing.ai_indexer_service._cached_preprocess",
        None,
    )

    # Act
    service._ensure_model_loaded()

    # Assert
    assert fake_open_clip.create_model_and_transforms.call_args.kwargs["cache_dir"] == str(
        tmp_path / "open_clip"
    )
    assert (tmp_path / "open_clip" / "bpe_simple_vocab_16e6.txt.gz").exists()
