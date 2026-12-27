from __future__ import annotations

from pathlib import Path

import yaml

from src.models import AppConfig, BaselineConfig, HypothesesSeedConfig

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "clubs.yaml"
DEFAULT_BASELINE_PATH = CONFIG_DIR / "baseline.yaml"
DEFAULT_HYPOTHESES_PATH = CONFIG_DIR / "hypotheses_seed.yaml"


def load_app_config(path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
    with Path(path).open("r", encoding="utf-8") as f:
        return AppConfig.model_validate(yaml.safe_load(f))


def load_baseline_config(path: Path | str = DEFAULT_BASELINE_PATH) -> BaselineConfig:
    with Path(path).open("r", encoding="utf-8") as f:
        return BaselineConfig.model_validate(yaml.safe_load(f))


def load_hypotheses_seed(path: Path | str = DEFAULT_HYPOTHESES_PATH) -> HypothesesSeedConfig:
    with Path(path).open("r", encoding="utf-8") as f:
        return HypothesesSeedConfig.model_validate(yaml.safe_load(f))
