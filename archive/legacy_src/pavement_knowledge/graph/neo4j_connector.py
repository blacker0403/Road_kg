"""Neo4j Bolt driver client with idempotent batch MERGE and explicit offline reporting."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from neo4j import GraphDatabase
from neo4j.exceptions import AuthError, Neo4jError, ServiceUnavailable

from .cypher_templates import (
    build_edge_batch_merge_cypher,
    build_node_batch_merge_cypher,
    generate_constraints_and_indexes_cypher,
)


@dataclass(frozen=True)
class Neo4jConfig:
    uri: str = "bolt://localhost:7687"
    user: str = "neo4j"
    password: str = ""
    database: str = "neo4j"
    batch_size: int = 2000

    @classmethod
    def from_env(cls, root: Path | None = None) -> Neo4jConfig:
        env_map: dict[str, str] = {}
        if root is not None:
            dotenv_path = root / ".env"
            if dotenv_path.exists():
                for line in dotenv_path.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and "=" in s:
                        k, v = s.split("=", 1)
                        env_map[k.strip()] = v.strip().strip('"').strip("'")
        uri = os.environ.get("NEO4J_URI") or env_map.get("NEO4J_URI") or "bolt://localhost:7687"
        user = os.environ.get("NEO4J_USER") or env_map.get("NEO4J_USER") or "neo4j"
        pwd = os.environ.get("NEO4J_PASSWORD") or env_map.get("NEO4J_PASSWORD") or ""
        db = os.environ.get("NEO4J_DATABASE") or env_map.get("NEO4J_DATABASE") or "neo4j"
        return cls(uri=uri, user=user, password=pwd, database=db)

    def has_configured_credentials(self) -> bool:
        return bool(self.password and self.password != "replace_with_local_password")


@dataclass
class Neo4jSyncStatus:
    attempted: bool
    executed: bool
    status: str
    uri: str
    database: str
    nodes_merged: int = 0
    edges_merged: int = 0
    message: str = ""


def _serialize_neo4j_prop(value: Any) -> Any:
    """Convert dict/nested JSON properties into JSON strings because Neo4j properties must be primitives or homogeneous arrays."""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, list):
        if any(isinstance(x, (dict, list)) for x in value):
            return json.dumps(value, ensure_ascii=False)
        return value
    return value


class Neo4jGraphClient:
    """Parameterized Neo4j Bolt importer & query executor."""

    def __init__(self, config: Neo4jConfig) -> None:
        self.config = config

    def probe_availability(self) -> tuple[bool, str]:
        if not self.config.has_configured_credentials():
            return (
                False,
                "未配置有效 NEO4J_PASSWORD（.env 未创建或仍为模板占位值），按规范不读取未授权凭据、不伪造在线导入结果。",
            )
        try:
            with GraphDatabase.driver(
                self.config.uri,
                auth=(self.config.user, self.config.password),
                connection_timeout=3.0,
            ) as driver:
                driver.verify_connectivity()
            return True, "Neo4j Bolt 连接核验通过。"
        except (ServiceUnavailable, AuthError, Neo4jError, OSError) as exc:
            return False, f"Neo4j 服务不可达或认证失败：{type(exc).__name__}: {exc}"

    def import_graph(
        self,
        entity_labels: list[str],
        nodes_by_label: dict[str, list[dict[str, Any]]],
        edges_by_type: dict[str, list[dict[str, Any]]],
        build_version: str,
    ) -> Neo4jSyncStatus:
        ok, msg = self.probe_availability()
        if not ok:
            return Neo4jSyncStatus(
                attempted=True,
                executed=False,
                status="not_executed_service_unavailable",
                uri=self.config.uri,
                database=self.config.database,
                message=msg,
            )

        total_nodes = 0
        total_edges = 0
        with GraphDatabase.driver(
            self.config.uri,
            auth=(self.config.user, self.config.password),
        ) as driver:
            with driver.session(database=self.config.database) as session:
                for ddl in generate_constraints_and_indexes_cypher(entity_labels):
                    if not ddl.startswith("//"):
                        session.run(ddl.rstrip(";")).consume()

                bsize = self.config.batch_size
                for label, items in nodes_by_label.items():
                    if not items:
                        continue
                    cypher = build_node_batch_merge_cypher(label)
                    prepared = [
                        {
                            "id": item["id"],
                            "props": {
                                k: _serialize_neo4j_prop(v)
                                for k, v in item.items()
                                if k != "id" and v is not None
                            },
                        }
                        for item in items
                    ]
                    for start in range(0, len(prepared), bsize):
                        batch = prepared[start : start + bsize]
                        session.execute_write(
                            lambda tx, q=cypher, r=batch: tx.run(
                                q, rows=r, build_version=build_version
                            ).consume()
                        )
                        total_nodes += len(batch)

                for rel_type, items in edges_by_type.items():
                    if not items:
                        continue
                    cypher = build_edge_batch_merge_cypher(rel_type)
                    prepared = [
                        {
                            "head": item["head"],
                            "tail": item["tail"],
                            "edge_key": item["edge_key"],
                            "props": {
                                k: _serialize_neo4j_prop(v)
                                for k, v in item.items()
                                if k not in ("head", "tail", "edge_key") and v is not None
                            },
                        }
                        for item in items
                    ]
                    for start in range(0, len(prepared), bsize):
                        batch = prepared[start : start + bsize]
                        session.execute_write(
                            lambda tx, q=cypher, r=batch: tx.run(
                                q, rows=r, build_version=build_version
                            ).consume()
                        )
                        total_edges += len(batch)

        return Neo4jSyncStatus(
            attempted=True,
            executed=True,
            status="completed_live_bolt_merge",
            uri=self.config.uri,
            database=self.config.database,
            nodes_merged=total_nodes,
            edges_merged=total_edges,
            message="Neo4j 在线幂等 MERGE 导入完成。",
        )

    def run_cypher_query(self, cypher: str, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        with GraphDatabase.driver(
            self.config.uri,
            auth=(self.config.user, self.config.password),
        ) as driver:
            with driver.session(database=self.config.database) as session:
                result = session.run(cypher, parameters)
                return [dict(record) for record in result]
