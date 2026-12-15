"""Knowledge v4. Read frozen inputs and write only the Phase 1 research directory."""
from pavement_knowledge.knowledge_v3 import ROOT

OUT = ROOT / "results/research/knowledge_v4"
RULES = ROOT / "ontology/rules/verified_standard_rules_v4.yaml"
EDGES = ROOT / "ontology/clause_edge_reviews_v4.jsonl"
QUESTIONS = ROOT / "data/benchmark/knowledge_v4_unexposed/questions_v4.jsonl"
H2 = ROOT / "results/research/agent_h2/3589abc3c4096ac303594ea2"
