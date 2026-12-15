from fastapi.testclient import TestClient

from pavement_knowledge.api.main import create_app
from pavement_knowledge.config import find_project_root


def test_research_demo_preserves_baseline_and_serves_curated_artifacts():
    with TestClient(create_app(find_project_root())) as client:
        response = client.get("/api/v1/experiments")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["version"] == "0.8.0-p8"
        topics = {t["id"]: t for t in data["research_topics"]}
        tasks = {task for t in topics.values() for task in t.get("p8_tasks", [])}
        assert tasks == {row["task"] for row in data["summary"]}

        figures = [f for t in topics.values() for f in t["figures"]]
        assert len(figures) == len({f["id"] for f in figures}) == 31
        assert all(f["caption"] and f["scope"] for f in figures)
        for figure in figures:
            assert client.get(figure["formats"].get("png") or figure["formats"]["svg"]).is_success

        validation = topics["credibility"]["tables"][0]
        assert sum(int(row["n"]) for row in validation["rows"]) == 70
        assert all(float(row["mean"]) == 1 for row in validation["rows"])
        assert client.get(validation["source"]).is_success
        assert len(topics["evidence"]["examples"]) == 3
        for path in ("results/research/research_delivery", "results/route_a/p17"):
            assert client.get(f"/research/artifacts/{path}/claim_evidence_matrix.csv").is_success
        assert client.get("/research/artifacts/results/research/credibility_and_robustness/observations.jsonl").status_code == 404
        assert client.get("/research/artifacts/configs/project.yaml").status_code == 404
