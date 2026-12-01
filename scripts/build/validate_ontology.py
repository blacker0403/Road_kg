"""Validate P3 definitions against the existing read-only facts database."""
from pavement_knowledge.config import find_project_root
from pavement_knowledge.ontology.audit import audit, write_outputs

if __name__ == "__main__":
    root = find_project_root()
    schema, report = audit(root)
    write_outputs(root, schema, report)
    print(f"Validated {len(report['tables'])} tables, {sum(report['nodes'].values())} node projections "
          f"and {sum(report['edges'].values())} relationship projections.")
