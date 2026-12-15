"""Check the local decision interface before offering any S1-dependent tools."""

from typing import Literal

from httpx import RequestError
from pydantic import BaseModel, ConfigDict, StrictBool

from .tools import Rejected


class _Artifacts(BaseModel):
    quality_manifest: StrictBool


class _Health(BaseModel):
    model_config = ConfigDict(strict=True)
    decision_contract: Literal["s1"]
    status: Literal["ok"]
    artifacts: _Artifacts


def check_s1(client) -> None:
    """Use a host-provided, trusted local client. Do not accept URLs from proposals."""
    try:
        response = client.get("/api/v2/health")
        if response.status_code != 200:
            raise Rejected("s1_unavailable")
        health = _Health.model_validate(response.json())
    except Rejected:
        raise
    except (RequestError, ValueError, OSError):
        raise Rejected("s1_unavailable") from None
    if not health.artifacts.quality_manifest:
        raise Rejected("s1_unavailable")
