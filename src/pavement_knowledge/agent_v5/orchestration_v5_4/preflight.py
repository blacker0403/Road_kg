"""Read-only startup checks. No repair, re-signing, project creation or V5 production state."""
from pathlib import Path
import json

import duckdb
import yaml

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import mainline_lock
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import audit
from ..agentic_v5_3.skills import catalogue
from ..capability_gate import CAPABILITIES
from ..config_v5 import ROOT, WORKSPACE, local_db_path_v5, mounted_database

CONFIG_PATH = ROOT / "configs/agent_v5/orchestration_v5_4.yaml"


class PreflightError(ValueError):
    pass


def isolated(path):
    """All mutable V5.4 state is external to the repository, including inherited stores."""
    path = Path(path).expanduser()
    if path.is_symlink() or path.resolve().is_relative_to(ROOT):
        raise ValueError("请为 V5.4 选择仓库外的独立目录")
    resolved = local_db_path_v5(path)
    parts = [s.casefold() for s in resolved.parts]
    if ("databases","agent_v5") in zip(parts,parts[1:]):
        raise ValueError("禁止使用 V5 生产状态目录")
    return resolved


def state_root(path):
    """Validate the inherited checkpoint path *before* either runtime opens its SQLite store."""
    root = isolated(path)
    checkpoint = root / WORKSPACE["checkpoints"].name
    for suffix in ("", "-wal", "-shm", "-journal"):
        isolated(checkpoint.with_name(checkpoint.name+suffix))
    return root


def load_config():
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def skills(config=None):
    paths = (config or load_config())["skill_paths"]
    root = ROOT / paths["current"]
    pins = (config or load_config())["skill_sha256"]
    if set(pins) != {"routing.yaml","skill_tabular_lookup.yaml","skill_constraint_delta.yaml"}:
        raise PreflightError("V5.4 技能清单不完整")
    for name, expected in pins.items():
        path = root/name
        if not path.is_file() or path.is_symlink() or sha256(path)!=expected:
            raise PreflightError("技能模板缺失或摘要不符 "+name)
    overlay = yaml.safe_load((root/"routing.yaml").read_text())
    original = catalogue()
    if set(overlay) != set(original):
        raise PreflightError("原技能路由覆盖不全")
    result = {k: v.model_dump() | overlay[k] for k,v in original.items()}
    for key in ("tabular_lookup", "constraint_delta"):
        card = yaml.safe_load((root/f"skill_{key}.yaml").read_text())
        if card["skill_id"] != key or card["version"] != "5.4" or not all(
                card.get(f) for f in ("scope", "action", "exception", "verify")):
            raise PreflightError("技能卡不完整")
        result[key] = card
    for card in result.values():
        if (not card.get("trigger") or not card.get("exclude") or not card.get("required_tools")
                or set(card["required_tools"]) - (set(CAPABILITIES) | {"query_project_table"})):
            raise PreflightError("技能引用未注册工具或缺少排除条件")
    return result


def asset_snapshot(config):
    """Cheap per-turn guard following the startup digest checks, without opening mutable production state."""
    files = [ROOT/v for v in config["dependencies"].values()]
    files += [CONFIG_PATH,ROOT/"configs/thesis_evaluation_v3/mainline_sha256.json"]
    files += [ROOT/config["skill_paths"]["current"]/name for name in config["skill_sha256"]]
    files += [ROOT/config["skill_paths"]["inherited"]/f"skill_{name}.yaml" for name in catalogue()]
    result = {}
    for path in files:
        stat = path.stat()
        result[str(path.relative_to(ROOT))] = (stat.st_ino,stat.st_size,stat.st_mtime_ns)
    return result


def preflight(*, config=None):
    cfg = config if config is not None else load_config()
    try:
        native = cfg["profiles"]["qwen4_native"]
        legacy = cfg["profiles"]["legacy_json"]
        if (cfg["version"] != "5.4" or cfg["context_ceiling"] != 262144 or cfg["compaction_ratio"] != .8
                or any(type(cfg[k]) is not int for k in ("context_ceiling", "max_tool_calls_per_step",
                                                          "max_repair_attempts", "max_steps", "max_candidates"))
                or cfg["max_tool_calls_per_step"] != 1 or cfg["max_repair_attempts"] != 1
                or cfg["max_steps"] != 8 or cfg["max_candidates"] != 4 or native["mode"] != "native_tools"
                or native["kv"] != "INT8" or native["parallel_tool_calls"] is not False
                or native["preserve_reasoning"] is not False or native["response_format"] != "json_schema"
                or cfg["profiles"]["offline"] != {"mode":"offline"} or legacy["mode"]!="legacy_json"
                or legacy["response_format"]!="json_object" or native["server"]!="Basalt 0.7.3"
                or native["model"]!="qwen4-35b-a3b" or not legacy["model"]
                or any(type(p["max_tokens"]) is not int or not 1<=p["max_tokens"]<=8192 for p in (native,legacy))
                or type(cfg["synthesize"]) is not bool or type(cfg["max_calls"]) is not int
                or cfg["default_profile"] != "offline" or not 0 < cfg["max_calls"] <= 500):
            raise PreflightError("V5.4 运行限制或模型配置无效")
        lock = mainline_lock(ROOT)
        paths = {k: ROOT/v for k,v in cfg["dependencies"].items()}
        for key in ("clauses", "rules", "inherited_rules", "anchors", "database", "catalogue", "knowledge", "template"):
            path = paths[key]
            if not path.is_file() or not path.stat().st_size or path.is_symlink():
                raise PreflightError(f"缺少启动依赖 {key} ({path.name})")
        if cfg["dependencies"] != load_config()["dependencies"] or cfg["skill_paths"] != load_config()["skill_paths"]:
            raise PreflightError("资源路径与启动清单不同")
        if sha256(paths["knowledge"]) != lock["artifacts"][str(paths["knowledge"].relative_to(ROOT))]:
            raise PreflightError("知识层清单摘要不符")
        pins = json.loads(paths["knowledge"].read_text())["inputs_sha256"] | lock["active"]
        inherited = ROOT/cfg["skill_paths"]["inherited"]
        for p in [paths[k] for k in ("clauses","rules","inherited_rules","anchors","catalogue","database")] + [
                inherited/f"skill_{name}.yaml" for name in catalogue()]:
            if sha256(p) != pins[str(p.relative_to(ROOT))]:
                raise PreflightError(f"依赖摘要不符 {p.name}")
        report = audit(paths["rules"], ROOT)
        if not report["passed"]:
            raise PreflightError("规则或逐字锚点未通过核验")
        if mounted_database().resolve() != paths["database"].resolve():
            raise PreflightError("DuckDB 挂载与清单不一致")
        # Bind the production SELECT itself so a missing mapping, source or metric column fails at startup.
        from .sql_artifact import MOUNTED_SQL
        with duckdb.connect(str(paths["database"]), read_only=True) as db:
            db.execute(MOUNTED_SQL + " LIMIT 0", [0])
            db.execute("SELECT segment_id, route_id FROM segment_master LIMIT 0")
        return dict(passed=True, read_only=True, anchors=report["spans"], rules=report["rules"],
                    skills=len(skills(cfg)), context_ceiling=cfg["context_ceiling"], config_sha256=sha256(CONFIG_PATH))
    except PreflightError:
        raise
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, duckdb.Error, yaml.YAMLError) as exc:
        raise PreflightError(f"启动依赖校验失败 ({type(exc).__name__})") from exc

