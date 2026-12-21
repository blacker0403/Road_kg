from uuid import uuid4

from fastapi.testclient import TestClient

from pavement_knowledge.agent_s03.server import build_agent, create_app

API = "/api/s03"
HEADER = "路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI"
ROW = "G1,上行,1,12000,12100,2025,沥青,88"
OTHER = ROW.replace("12000,12100", "12100,12200").replace(",88", ",0")


def ok(response):
    assert response.status_code == 200, response.text[:200]
    return response.json()


class Work:
    def __init__(self, path, mode="offline"):
        self.agent = build_agent(path, mode)
        self.c = TestClient(
            create_app(self.agent), base_url="http://127.0.0.1:8787", client=("127.0.0.1", 12000)
        )
        self.c.headers["X-S03-Token"] = self.boot()["token"]

    def close(self):
        self.c.close()
        self.agent.close()

    def boot(self):
        return ok(self.c.get(API + "/bootstrap"))

    def create(self, **kwargs):
        return ok(self.c.post(API + "/drafts", json=kwargs or {"name": "演练"}))

    def upload(self, d, *rows, header=HEADER, name="原表.csv"):
        return ok(
            self.c.post(
                self.path(d) + "/files",
                params={"revision": d["revision"], "name": name},
                content=("\n".join([header, *rows]) + "\n").encode(),
                headers={"Content-Type": "application/octet-stream"},
            )
        )

    @staticmethod
    def path(d):
        return API + "/drafts/" + d["draft_id"]

    def post(self, d, action="preview", **kwargs):
        return self.c.post(self.path(d) + "/" + action, json={"revision": d["revision"], **kwargs})

    def ready(self, *rows, **kwargs):
        return ok(self.post(self.upload(self.create(**kwargs), *rows)))

    @staticmethod
    def auth(d):
        return dict(confirmation=d["confirmation"], request_id=uuid4().hex, project_id=d["project_id"])

    def confirm(self, d, **auth):
        return self.c.post(self.path(d) + "/confirm", json=auth or self.auth(d))
