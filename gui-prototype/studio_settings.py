"""Studio model preferences, Ollama inventory, and immutable job configuration."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit, urlunsplit

from ai_translator.evaluation.config import EvaluationConfig, EvaluatorModel
from ai_translator.translation.config import ModelConfig, TranslationConfig
from ai_translator.translation.errors import OllamaError
from ai_translator.translation.ollama import OllamaClient


ROLES = ("primary", "alternate", "judge")
MODEL_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]*")


def model_key(name):
    return (name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest").casefold()


def public_endpoint(endpoint):
    parsed = urlsplit(endpoint)
    return urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], parsed.path, "", ""))


class StudioSettings:
    def __init__(self, path, translation, evaluation):
        self.path = path
        self.translation = translation
        self.evaluation = evaluation

    def configs(self):
        return TranslationConfig.from_file(self.translation), EvaluationConfig.from_file(self.evaluation)

    def selection(self, translation, evaluation):
        if self.path.is_file():
            return json.loads(self.path.read_text(encoding="utf-8"))
        ordered = list(dict.fromkeys(["ministral", "gemma", *translation.candidate_models, *translation.models]))
        writers = []
        writer_tags = set()
        for name in ordered:
            if name not in translation.models:
                continue
            tag = model_key(translation.models[name].model_name)
            if tag not in writer_tags:
                writers.append(name)
                writer_tags.add(tag)
            if len(writers) == 2:
                break
        judges = list(dict.fromkeys(["qwen", *evaluation.candidate_models, *evaluation.evaluator_models]))
        judge = next((name for name in judges if name in evaluation.evaluator_models
                      and model_key(evaluation.evaluator_models[name].model_name) not in writer_tags), None)
        return dict(zip(ROLES, [*(writers + ["", ""])[:2], judge or ""]))

    @staticmethod
    def resolve(selection, translation, evaluation):
        def load(role, models, model_type):
            name = selection.get(role)
            if not isinstance(name, str) or not name:
                raise ValueError("Select a primary writer, alternate writer, and judge.")
            if name in models and "," not in name and name == name.strip():
                return models[name]
            if MODEL_TAG.fullmatch(name) and (":" in name or "/" in name):
                return model_type(name, name)
            raise ValueError("Select a configured alias or installed Ollama model tag.")

        primary = load("primary", translation.models, ModelConfig)
        alternate = load("alternate", translation.models, ModelConfig)
        judge = load("judge", evaluation.evaluator_models, EvaluatorModel)
        primary_tag, alternate_tag, judge_tag = map(model_key, (primary.model_name, alternate.model_name, judge.model_name))
        if primary_tag == alternate_tag:
            raise ValueError("Choose two different writer models.")
        if judge_tag in {primary_tag, alternate_tag}:
            raise ValueError("Choose a judge that uses a different model from both writers.")
        return (primary, alternate), judge

    @staticmethod
    def inventory(translation, evaluation):
        results = {}
        for config in (translation, evaluation):
            if config.base_url in results:
                continue
            try:
                rows = OllamaClient(config.base_url, timeout_seconds=min(5, config.timeout_seconds)).list_models()
                results[config.base_url] = {"models": {
                    row["name"]: row.get("digest") for row in rows if isinstance(row, dict)
                    and isinstance(row.get("name"), str) and MODEL_TAG.fullmatch(row["name"])
                }, "reachable": True}
            except OllamaError:
                results[config.base_url] = {"models": {}, "reachable": False}
        return results

    @staticmethod
    def validate_available(writers, judge, translation, evaluation, inventory):
        for label, config, models in (("Writers", translation, writers), ("Judge", evaluation, [judge])):
            connection = inventory[config.base_url]
            if not connection["reachable"]:
                raise ValueError(f"{label} could not reach Ollama at {public_endpoint(config.base_url)}.")
            available = {model_key(name) for name in connection["models"]}
            missing = [model.model_name for model in models if model_key(model.model_name) not in available]
            if missing:
                raise ValueError(f"{label} could not find {', '.join(missing)} on {public_endpoint(config.base_url)}.")

    def view(self, *, check=False):
        translation, evaluation = self.configs()
        selection = self.selection(translation, evaluation)
        inventory = self.inventory(translation, evaluation) if check else {}

        def provider(config, configured, roles):
            endpoint = config.base_url
            connection = inventory.get(endpoint)
            options = {alias: model.model_name for alias, model in configured.items() if "," not in alias}
            for role in roles:
                chosen = selection.get(role)
                if chosen and chosen not in options:
                    options[chosen] = chosen
            if connection is not None:
                configured_tags = {model_key(name) for name in options.values()}
                options.update({name: name for name in connection["models"]
                                if name not in options and model_key(name) not in configured_tags})
            installed = {model_key(name) for name in connection["models"]} if connection else set()
            reachable = connection["reachable"] if connection is not None else None
            return {"endpoint": public_endpoint(endpoint), "reachable": reachable,
                    "models": [{"id": alias, "tag": name, "installed": model_key(name) in installed if reachable else None}
                               for alias, name in options.items()]}

        return {"selection": selection,
                "writers": provider(translation, translation.models, ROLES[:2]),
                "judge": provider(evaluation, evaluation.evaluator_models, ROLES[2:])}

    def save(self, data):
        translation, evaluation = self.configs()
        writers, judge = self.resolve(data, translation, evaluation)
        if any(writer.alias not in translation.models for writer in writers) or judge.alias not in evaluation.evaluator_models:
            inventory = self.inventory(translation, evaluation)
            self.validate_available(writers, judge, translation, evaluation, inventory)
        selection = dict(zip(ROLES, [writers[0].alias, writers[1].alias, judge.alias]))
        pending = self.path.with_suffix(".tmp")
        pending.write_text(json.dumps(selection, indent=2) + "\n", encoding="utf-8")
        pending.replace(self.path)
        return self.view()


def _toml_value(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_value(key)} = {_toml_value(item)}" for key, item in value.items()) + " }"
    raise ValueError(f"Unsupported TOML option value: {type(value).__name__}")


def _write_toml(path, sections):
    lines = []
    for name, options in sections.items():
        lines.append(f"[{name}]")
        lines.extend(f"{_toml_value(key)} = {_toml_value(value)}" for key, value in options.items() if value is not None)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def snapshot_settings(directory, target, translation, evaluation, writers, judge):
    """Write the effective CLI inputs so preferences can change during a run."""
    prompt_path = None
    if translation.prompt_file:
        prompt_path = "writer-prompt.txt"
        (directory / prompt_path).write_bytes(translation.prompt_file.read_bytes())
    _write_toml(directory / "translation.toml", {
        "ollama": {"base_url": translation.base_url, "timeout_seconds": translation.timeout_seconds},
        "translation": {"candidate_models": [writer.alias for writer in writers],
                        "target_locale": target["locale"], "target_reading_level": target.get("readingLevel"),
                        "task_kind": "simplification" if target.get("readingLevel") else "translation",
                        "temperature": translation.temperature, "num_ctx": translation.num_ctx,
                        "num_predict": translation.num_predict, "prompt_file": prompt_path},
        "models": {writer.alias: {"name": writer.model_name, "options": writer.options} for writer in writers},
    })
    _write_toml(directory / "evaluation.toml", {
        "ollama": {"base_url": evaluation.base_url, "timeout_seconds": evaluation.timeout_seconds},
        "evaluation": {"candidate_models": [judge.alias], "plugins": evaluation.plugin_ids,
                       "batch_size": evaluation.batch_size, "temperature": evaluation.temperature,
                       "num_ctx": evaluation.num_ctx},
        "evaluator_models": {judge.alias: {"name": judge.model_name, "options": judge.options}},
    })
