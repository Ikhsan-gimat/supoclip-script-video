from types import SimpleNamespace

import pytest

from src.media import transcription


def test_retries_once_after_corrupt_official_whisper_download(monkeypatch, tmp_path):
    checkpoint = tmp_path / "whisper" / "small.pt"
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b"partial model")
    loaded_model = object()
    calls = 0

    def load_model(name):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Model SHA256 checksum does not match")
        return loaded_model

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(transcription, "_WHISPER_AVAILABLE", True)
    monkeypatch.setattr(
        transcription,
        "_whisper",
        SimpleNamespace(_MODELS={"small": "https://example.invalid/small.pt"}, load_model=load_model),
    )
    transcription._WHISPER_MODEL_CACHE.clear()

    assert transcription._get_whisper_model("small") is loaded_model
    assert calls == 2
    assert not checkpoint.exists()


def test_does_not_delete_checkpoint_for_an_unrelated_load_error(monkeypatch, tmp_path):
    checkpoint = tmp_path / "whisper" / "small.pt"
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b"existing model")

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(transcription, "_WHISPER_AVAILABLE", True)
    monkeypatch.setattr(
        transcription,
        "_whisper",
        SimpleNamespace(
            _MODELS={"small": "https://example.invalid/small.pt"},
            load_model=lambda _name: (_ for _ in ()).throw(RuntimeError("out of memory")),
        ),
    )
    transcription._WHISPER_MODEL_CACHE.clear()

    with pytest.raises(RuntimeError, match="out of memory"):
        transcription._get_whisper_model("small")
    assert checkpoint.exists()
