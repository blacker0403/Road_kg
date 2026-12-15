"""Active helpers and API imports do not depend on archived or comparison YAML."""
import subprocess
import sys

from pavement_knowledge import config
from pavement_knowledge.agent_v4 import ROOT


def test_only_active_settings_are_loaded(tmp_path, monkeypatch):
    assert not hasattr(config, "load_config")
    assert not hasattr(config, "load_retrieval_settings")
    (tmp_path/"pyproject.toml").touch()
    (tmp_path/".env").write_text('PK_LLM_MODEL="from-file"\n')
    assert config.find_project_root(tmp_path/"nested") == tmp_path.resolve()
    assert config.read_local_env(tmp_path) == {"PK_LLM_MODEL": "from-file"}
    monkeypatch.setenv("PK_LLM_MODEL", "from-env")
    assert config.load_llm_settings(tmp_path)["model"] == "from-env"


def test_api_imports_without_prior_screening_config():
    code = """
import sys
def without_prior(event, args):
    if event == "open" and str(args[0]).endswith("/prior_screening.yaml"):
        raise FileNotFoundError("prior_screening.yaml")
sys.addaudithook(without_prior)
from pavement_knowledge.core.rules_eval import OPS, Screening
from pavement_knowledge.research_v3_ui import api
from pavement_knowledge.agent_v4 import server
from pavement_knowledge.thesis_evaluation_v3 import blind_cases
assert OPS[">"](2, 1)
try:
    Screening()
except FileNotFoundError as exc:
    assert str(exc) == "prior_screening.yaml"
else:
    raise AssertionError("the comparison model must require its prior configuration")
"""
    subprocess.run([sys.executable, "-B", "-W", "error::FutureWarning", "-c", code], cwd=ROOT, check=True)
