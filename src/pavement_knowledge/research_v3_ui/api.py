"""No write routes. The sole POST evaluates an in-memory, single-unit scenario."""
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import ROOT
from .repository import ResearchRepository, SCENARIOS


class Counterfactual(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    segment_id: str = Field(min_length=1)
    selected_packages: list[str]
    assume_pass: bool


def create_research_v3_app(root=ROOT, config_path=None, repository=None):
    repo = repository if repository is not None else ResearchRepository(root, config_path)
    app = FastAPI(title="养护研究工作台", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repo
    prefix = "/api/v3_research"

    @app.exception_handler(KeyError)
    async def missing(_, exc):
        return JSONResponse({"detail": "Unknown unit, corridor, ledger or worksheet"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/")
    def home():
        return RedirectResponse("/research_v2/")

    @app.get(prefix + "/health")
    def health():
        return dict(status="ok", read_only=True, manifests=repo.manifests, unit_count=len(repo.units),
                    pcst_ablation_rows=len(repo.ablation))

    @app.get(prefix + "/network_meta")
    def network_meta():
        return repo.network_meta()

    @app.get(prefix + "/strip_map")
    def strip_map(route_id: str, direction: str | None = None, lane: str | None = None,
                  budget_yuan: int | None = Query(None, ge=0), gap_mode: str | None = None,
                  route_cap: float = Query(1., gt=0, le=1)):
        return repo.strip_map(route_id, direction, lane, budget_yuan, gap_mode, route_cap)

    @app.get(prefix + "/unit/{segment_id:path}")
    def unit(segment_id: str):
        return repo.unit(segment_id)

    @app.post(prefix + "/counterfactual_voi")
    def counterfactual_voi(body: Counterfactual):
        return repo.counterfactual_voi(**body.model_dump())

    @app.get(prefix + "/smaa_matrix")
    def smaa_matrix(weight_regime: str | None = None, scenario: str = SCENARIOS[0],
                    route_id: str | None = None, top_k: int | None = Query(None, ge=1)):
        return repo.smaa_matrix(weight_regime, scenario, route_id, top_k)

    @app.get(prefix + "/pareto_frontier")
    def pareto_frontier(gap_mode: str | None = None, route_cap: float = Query(1., gt=0, le=1),
                        budget_yuan: int | None = Query(None, ge=0)):
        return repo.pareto_frontier(gap_mode, route_cap, budget_yuan)

    @app.get(prefix + "/ledgers")
    def ledgers():
        return repo.ledgers.items

    @app.get(prefix + "/ledgers/{ledger_id}")
    def ledger(ledger_id: str, limit: int = Query(15, ge=1, le=200), offset: int = Query(0, ge=0),
               download: Literal["0", "1"] = "0", sheet: str | None = None):
        if download == "1":
            name, data, _ = repo.ledgers.files[ledger_id]
            mime = ("text/csv" if name.endswith(".csv") else
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            return Response(data, media_type=mime, headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
        return repo.ledgers.preview(ledger_id, limit, offset, sheet)

    app.mount("/research_v2", StaticFiles(directory=Path(root) / "app/research_v2", html=True), name="research_v2")
    return app
