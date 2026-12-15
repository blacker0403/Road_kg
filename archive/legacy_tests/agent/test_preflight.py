import httpx
import pytest

from pavement_knowledge.agent.preflight import check_s1
from pavement_knowledge.agent.tools import Rejected


class Client:
    def __init__(self, http_status=200, **changes):
        self.status_code = http_status
        self.changes = changes

    def get(self, path):
        assert path == "/api/v2/health"
        return self

    def json(self):
        return {"decision_contract": "s1", "status": "ok",
                "artifacts": {"quality_manifest": True}, **self.changes}


def test_s1_ready():
    check_s1(Client(active_rules=26))


@pytest.mark.parametrize("changes", [
    {"decision_contract": "v2"}, {"status": "degraded"}, {"artifacts": {}},
    {"artifacts": {"quality_manifest": False}}, {"artifacts": {"quality_manifest": 1}},
])
def test_wrong_contract_or_unready(changes):
    with pytest.raises(Rejected, match="s1_unavailable"):
        check_s1(Client(**changes))


def test_no_fallback_on_http_failure():
    with pytest.raises(Rejected, match="s1_unavailable"):
        check_s1(Client(503))


@pytest.mark.parametrize("error", [httpx.ReadTimeout, OSError, ValueError])
def test_failed_health_check_has_one_sanitized_error(error):
    class BrokenClient:
        def get(self, path):
            raise error("private connection details")

    with pytest.raises(Rejected, match="^s1_unavailable$"):
        check_s1(BrokenClient())
