import sys
from pathlib import Path

import pytest


@pytest.fixture
def studio_models(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gui-prototype"))
    import studio_settings

    translation = tmp_path / "writer-source.toml"
    evaluation = tmp_path / "judge-source.toml"
    prompt = tmp_path / "custom.txt"
    prompt.write_text("Original prompt.", encoding="utf-8")
    translation.write_text(
        '[ollama]\nbase_url = "http://writers:11434"\n'
        '[translation]\nnum_ctx = 4096\ntarget_reading_level = "4th grade"\nprompt_file = "custom.txt"\n'
        '[models.ministral]\nname = "ministral:8b"\n[models.ministral.options]\nnum_predict = 64\n'
        '[models.gemma]\nname = "gemma:4b"\n', encoding="utf-8",
    )
    evaluation.write_text(
        '[ollama]\nbase_url = "http://judge:11434"\n[evaluation]\nbatch_size = 3\n'
        '[evaluator_models.qwen]\nname = "qwen:4b"\n[evaluator_models.qwen.options]\nthink = false\n',
        encoding="utf-8",
    )

    def inventory(client):
        names = (["ministral:8b", "gemma:4b", "granite:8b"] if client.base_url.endswith("writers:11434")
                 else ["qwen:4b", "judge:latest"])
        return [{"name": name, "digest": f"digest-{name}"} for name in names]

    monkeypatch.setattr(studio_settings.OllamaClient, "list_models", inventory)
    return studio_settings, studio_settings.StudioSettings(tmp_path / "settings.json", translation, evaluation), prompt


def test_studio_lists_installed_models_and_persists_selections(studio_models):
    _module, settings, _prompt = studio_models
    assert settings.view()["selection"] == {"primary": "ministral", "alternate": "gemma", "judge": "qwen"}
    checked = settings.view(check=True)
    assert checked["writers"]["reachable"] and checked["judge"]["reachable"]
    assert {"id": "granite:8b", "tag": "granite:8b", "installed": True} in checked["writers"]["models"]
    assert {"id": "judge:latest", "tag": "judge:latest", "installed": True} in checked["judge"]["models"]

    selection = {"primary": "granite:8b", "alternate": "gemma", "judge": "judge:latest"}
    settings.save(selection)
    assert settings.view()["selection"] == selection
    with pytest.raises(ValueError, match="different writer models"):
        settings.save({**selection, "primary": "gemma:4b"})
    with pytest.raises(ValueError, match="different model from both writers"):
        settings.save({**selection, "judge": "granite:8b"})
    with pytest.raises(ValueError, match="could not find"):
        settings.save({**selection, "judge": "missing:latest"})
    assert settings.view()["selection"] == selection


def test_studio_job_config_keeps_model_options_and_custom_prompt(studio_models, tmp_path):
    module, settings, prompt = studio_models
    translation, evaluation = settings.configs()
    writers, judge = settings.resolve(
        {"primary": "ministral", "alternate": "granite:8b", "judge": "qwen"}, translation, evaluation,
    )
    run = tmp_path / "run"
    run.mkdir()
    module.snapshot_settings(run, {"locale": "es"}, translation, evaluation, writers, judge)
    settings.save({"primary": "gemma", "alternate": "ministral", "judge": "judge:latest"})
    prompt.write_text("Later unrelated edit.", encoding="utf-8")
    writers_config = module.TranslationConfig.from_file(run / "translation.toml")
    judge_config = module.EvaluationConfig.from_file(run / "evaluation.toml")
    assert writers_config.candidate_models == ("ministral", "granite:8b")
    assert writers_config.target_locale == "es" and writers_config.target_reading_level is None
    assert writers_config.models["ministral"].options == {"num_predict": 64}
    assert writers_config.num_ctx == 4096
    assert writers_config.prompt_file.read_text(encoding="utf-8") == "Original prompt."
    assert judge_config.evaluator_models["qwen"].options == {"think": False} and judge_config.batch_size == 3
