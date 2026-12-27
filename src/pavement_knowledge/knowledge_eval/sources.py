"""Independent observation keys for the evaluation samples and case oracle."""

from ..agent_v6.unified_project import seed_quality_keys


def blocked_keys(db) -> frozenset[tuple[str, int]]:
    seeds = seed_quality_keys()
    columns = {
        row[0]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'inspections'"
        ).fetchall()
    }
    if not {"inspection_id", "paired_pqi_inspection_id", "evaluation_year"} <= columns:
        return frozenset(seeds)
    keys = set(seeds)
    for pci, pqi, year in db.execute(
        "SELECT inspection_id, paired_pqi_inspection_id, evaluation_year FROM inspections "
        "WHERE paired_pqi_inspection_id IS NOT NULL AND inspection_id IS NOT NULL"
    ).fetchall():
        if (pqi, year) in seeds or (pci, year) in seeds:
            keys.update(((pci, year), (pqi, year)))
    return frozenset(keys)
