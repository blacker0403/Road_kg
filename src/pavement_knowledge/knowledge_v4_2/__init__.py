"""Isolated 2025 knowledge extension. Observations and scenario priors stay separate."""
from pathlib import Path

from pavement_knowledge.core.io import ROOT, read_yaml

CONFIG = ROOT / "configs/knowledge_v4_2/knowledge_v4_2.yaml"
ANCHORS = CONFIG.with_name("normative_extensions_v4_2.yaml")
KNOWLEDGE_KIND = "research_prior_or_scenario"


def load_config(path=CONFIG):
    config = read_yaml(Path(path))
    if config["transform_version"] != "knowledge_v4_2" or any(
        scope["knowledge_kind"] != KNOWLEDGE_KIND
        for scope in (config, config["esal"], config["rut"], config["empirical_bayes"])
    ):
        raise ValueError("Invalid knowledge version or scenario provenance")
    return config
