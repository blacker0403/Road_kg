"""Build and seal the Pred-S0 lane-segment panel."""

import json
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from pavement_knowledge.prediction.panel_builder import (
    FEATURE_GROUPS, MAINT_REGIME_FLAGS, build_panel, pqi_parity, split_content_sha256, validate_panel,
)
from pavement_knowledge.prediction.schemas import PanelMetadata, PanelSplitMetadata

ROOT = Path(__file__).resolve().parents[2]


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def main() -> None:
    config_path = ROOT / "configs/prediction/dataset_v1.yaml"
    config = yaml.safe_load(config_path.read_text("utf-8"))
    database, output, manifest = (ROOT / config[name] for name in ("database", "panel", "manifest"))
    base_years, top_k = config["base_years"], config["case_prior_top_k"]
    print("Reading asphalt observations and building year-gated features", flush=True)
    minimum = config["min_inspection_coverage_ratio"]
    panel, annual_count, selection = build_panel(database, base_years, top_k, minimum)
    checks = validate_panel(panel, base_years, top_k, minimum)
    parity = pqi_parity(database, through_year=max(base_years["val"]) + 1)
    if set(panel["route_id"]) - set(parity) or any(
        rows["mae"] is not None and rows["mae"] >= 0.005 for rows in parity.values()
    ):
        raise ValueError(f"PQI synthesis must match the observed pre-test PQI on each route: {parity}")

    output.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    splits = {}
    table = pa.Table.from_pandas(panel, preserve_index=False)
    with TemporaryDirectory(dir=output.parent) as temp_dir:
        temporary_panel = Path(temp_dir) / output.name
        with pq.ParquetWriter(
            temporary_panel, table.schema, compression="zstd", write_statistics=["split"], write_page_checksum=True,
        ) as writer:
            for split in ("train", "val", "test"):
                mask = panel["split"].eq(split)
                rows = panel[mask]
                full = int(rows["input_mode"].eq("full_5").sum())
                target_full = int(rows["eval_target_full_5"].sum())
                splits[split] = PanelSplitMetadata(
                    rows=len(rows), input_full_5=full, input_pci_fallback=len(rows) - full,
                    eval_target_full_5=target_full, full_input_partial_target=full - target_full,
                    natural_regime=int(rows["eval_only_is_natural_regime"].sum()),
                    spatial_blocks=rows["spatial_block_id"].nunique(),
                    by_base_year=rows["evaluation_year"].value_counts().sort_index().to_dict(),
                    maintenance_regime_exclusions={
                        "any": int(rows["eval_only_has_t_or_t1_maint"].sum()),
                        **{kind: int(rows[flag].sum()) for kind, flag in MAINT_REGIME_FLAGS.items()},
                    },
                )
                writer.write_table(table.filter(pa.array(mask)))
        with pq.ParquetFile(temporary_panel, page_checksum_verification=True) as reader:
            split_digests = {split: split_content_sha256(reader.read_row_group(i)) for i, split in enumerate(splits)}
        metadata = PanelMetadata(
            version=config["version"], rows=len(panel), unique_segment_years=annual_count, columns=len(panel.columns),
            splits=splits, base_years=base_years, routes=panel["route_id"].value_counts().sort_index().to_dict(),
            feature_groups=FEATURE_GROUPS,
            sha256={
                config["database"]: sha256(database), config["panel"]: sha256(temporary_panel),
                str(config_path.relative_to(ROOT)): sha256(config_path),
            },
            split_digests=split_digests,
            checks=checks,
            temporal_policy={
                "observation_time": "Evaluation/traffic year is the retrospective observation cutoff.",
                "availability": "Actual historical availability dates are unknown. Maintenance inputs also require "
                                "a matching, non-backfilled source table dated at or before the base year.",
                "structure": "Asphalt-compatible static snapshot used as retrospective context. "
                             "Structure effective dates are unknown.",
                "history": "Exact calendar lags; rolling min and population standard deviation through the base year.",
                "maintenance": "Lane-compatible annotations, unknown-lane candidates and known conflicts are distinct. "
                               "Year conflicts enter K1 once both annotations have eligible year evidence.",
                "case_priors": f"Top {top_k} binned Gower matches outside the query route and block whose outcome year "
                               "is at or before the base year. Priors summarize observed changes across regimes. "
                               "Heavy traffic from suspected outliers is treated as missing in the comparison.",
                "prior_reference_ids": "Reference lists index panel_row_id in the complete sealed panel.",
                "natural_regime": "Exclude every linked lane, direction candidate or conflict event in t/t+1. Counts "
                                  "by type may overlap. Actual intervention status may be unknown.",
                "frozen_test": "Pred-S1 verifies the whole-file byte hash and decodes only train and val row groups.",
            },
        )
        content = metadata.model_dump(mode="json")
        content.update(
            pqi_formula_parity_pre_test=parity,
            inspection_selection=selection,
            split_digest_format="SHA-256 of Arrow IPC stream with combined chunks and no schema metadata",
            traffic_rows_with_source=int(panel["traffic_year"].notna().sum()),
            traffic_rows_without_source=int(panel["traffic_year"].isna().sum()),
            traffic_rows_with_quality_flag=int(panel["traffic_has_quality_flag"].eq(True).sum()),
            traffic_rows_with_suspected_outlier=int(panel["traffic_is_suspected_outlier"].eq(True).sum()),
            rows_with_structure_boundary=int(panel["is_structure_boundary_t"].sum()),
            rows_with_full_history_prior=int(panel["has_hist_prior_t"].sum()),
            rows_with_pci_history_prior=int(panel["has_hist_pci_prior_t"].sum()),
        )
        temp_manifest = Path(temp_dir) / manifest.name
        temp_manifest.write_text(json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")
        temporary_panel.replace(output)
        temp_manifest.replace(manifest)
    for split, summary in splits.items():
        print(f"{split}: {summary.model_dump()}")
    print(f"Wrote {len(panel):,} transitions to {output.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
