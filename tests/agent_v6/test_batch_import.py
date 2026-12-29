"""Exercise batch creation with temporary projects, both HTTP and the actual ES module."""
from collections import Counter
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
from time import time
from zipfile import ZipFile, ZipInfo

from fastapi.testclient import TestClient
from openpyxl import Workbook
import pandas as pd
import pytest

from pavement_knowledge.agent_v6 import batch_import as batch, supplemental_tables as tables
from test_server_v6 import UI, client, ok, run_panel, workbench

API = "/api/v6/projects/batch_import"
HEADER = ["路线编码", "单元编号", "起点桩号", "终点桩号", "PCI"]
ROW = ["G80", "A", 1000, 1100, 92]
TRAFFIC = [["路线编码", "起点桩号", "终点桩号", "年份", "重车数量"], ["G80", 1000, 1100, 2022, 45]]
CSV = "路线编码,单元编号,起点桩号,终点桩号,PCI\nG80,A,1000,1100,91\n".encode()


def book(**sheets):
    data = BytesIO()
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(data)
    wb.close()
    return data.getvalue()


def archive(entries):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        for name, content in entries:
            z.writestr(name, content)
    return data.getvalue()


def snapshot(folder):
    return {str(f.relative_to(folder)): (f.stat().st_mtime_ns, sha256(f.read_bytes()).hexdigest() if f.is_file() else None)
            for f in folder.rglob("*")}


def selection(data, name="西段"):
    return dict(batch_token=data["batch_token"], display_name=name,
                items=[i for i in data["items"] if i["recommended"]])


def test_batch_api_isolated_precheck_commit_and_archive(client, tmp_path, monkeypatch):
    first = book(封面=[["说明"]], 年度2021=[HEADER, ROW], 年度2022=[HEADER, [], ROW], 流量=TRAFFIC, 空表=[])
    more = book(年度2024=[HEADER, ROW], 年度2025=[HEADER, ROW])
    root = tmp_path / "projects"
    calls = []
    real = tables._publish

    def spy(*args):
        calls.append(args[0])
        return real(*args)

    monkeypatch.setattr(tables, "_publish", spy)
    data = ok(client.post(API + "/stage", files=[("files", ("后期.xlsx", more)), ("files", ("首期.xlsx", first))],
                          data={"relative_paths": json.dumps(["西段/后期.xlsx", "西段/首期.xlsx"])}))
    assert len(data["role_field_options"]) == 7 and len(data["items"]) == 7
    assert all(i["relative_path"].startswith("西段/") for i in data["items"])
    assert {i["sheet_name"] for i in data["items"] if i["role"] == "skip"} == {"封面", "空表"}
    token = data["batch_token"]
    folder = root / "_staging" / ("batch_" + token)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    extra = ok(client.post(API + "/stage", files=[("file", ("年报2023.csv", CSV)), ("files", ("同一份.xlsx", first))],
                           data={"batch_token": token}))
    assert len(extra["items"]) == 1 and "重复" in extra["skipped_files"][0]["reason"]
    item, = extra["items"]
    assert item["suggested_year"] == 2023 and item["recommended"]
    assert stat.S_IMODE((folder / item["file_id"]).stat().st_mode) == 0o444
    preview = ok(client.post(API + "/preview_item", json=dict(batch_token=token, file_id=item["file_id"],
                                                              role="section", sheet_name=None)))
    assert preview["role"] == "section" and preview["layout_signature"] != item["layout_signature"]
    body = selection(data)
    body["items"].append(item)
    before = snapshot(root)
    checked = ok(client.post(API + "/precheck", json=body))
    assert snapshot(root) == before and len(calls) == 1 and not calls[0].is_relative_to(root)
    assert checked["years"] == list(range(2021, 2026)) and checked["routes"] == ["G80"]
    assert checked["inspection_count"] == checked["panel_rows"] == 5
    assert checked["unit_count"] == checked["supplemental_count"] == 1
    assert len(checked["table_results"]) == 6 and checked["summary"]["appended_source_count"] == 2
    assert checked["summary"]["traffic_matched_rows"] > 0
    assert {"summary", "audit_counts", "audit_preview", "warnings"} <= checked.keys()
    created = ok(client.post(API + "/commit", json=body))
    assert len(calls) == 2 and calls[1].is_relative_to(root)
    assert created["years"] == checked["years"] and created["summary"] == checked["summary"]
    project = root / created["project_id"]
    assert (project / "originals/首期.xlsx").read_bytes() == first
    assert not folder.exists() and client.post(API + "/commit", json=body).status_code == 404
    panel = pd.read_parquet(project / "panel.parquet")
    assert panel.loc[panel.as_of_year == 2022, "source_row"].item() == 3
    assert set(panel.segment_id) == {"A"}
    manifest = json.loads((project / "supplemental/manifest.json").read_text())
    assert len(manifest["base_sources"]) == 3
    assert all((project / tables._archive(t)).is_file() for t in tables._items(manifest))


def test_auth_boundaries_and_delete(tmp_path):
    with TestClient(workbench(tmp_path)) as c:
        token = ok(c.get("/api/v6/health"))["host_token"]
        for route in ("stage", "preview_item", "precheck", "commit"):
            assert c.post(API + "/" + route).status_code == 403
        assert c.delete(API + "/none").status_code == 403
        c.headers["x-v6-host-token"] = token
        assert c.post(API + "/stage", headers={"origin": "https://elsewhere.invalid"}).status_code == 403
        assert c.post(API + "/stage", headers={"content-length": str(151 * 1024**2)}).status_code == 413
        assert c.post(API + "/stage", json={}).status_code == 422
        assert c.post(API + "/stage", files={"file": ("test.csv", CSV)},
                      data={"relative_paths": "[]"}).status_code == 422
        data = ok(c.post(API + "/stage", files={"file": ("test.csv", CSV)}))
        assert ok(c.delete(API + "/" + data["batch_token"]))["discarded"]
        assert c.delete(API + "/" + data["batch_token"]).status_code == 404


def test_validation_retry_and_conflict(client, tmp_path, monkeypatch):
    raw = book(流量=TRAFFIC, 检测2024=[HEADER, ROW], 异常=[TRAFFIC[0], ["G80", 1100, 1000, 2024, 1]])
    data = ok(client.post(API + "/stage", files={"file": ("本地.xlsx", raw)}))
    body = selection(data)
    before = snapshot(tmp_path / "projects")
    for route in ("precheck", "commit"):
        error = client.post(API + "/" + route, json=body)
        assert error.status_code == 422 and "本地.xlsx / 异常" in error.json()["detail"]
        assert "终点桩号" in error.json()["detail"] and str(tmp_path) not in error.text
        assert before == snapshot(tmp_path / "projects")
    assert client.post(API + "/precheck", json=body | {"items": body["items"][:1]}).status_code == 422
    body["items"].pop()
    with monkeypatch.context() as patch:
        patch.setattr(tables, "_publish", lambda *args: (_ for _ in ()).throw(OSError("/private/secret")))
        bad = client.post(API + "/commit", json=body)
        assert bad.status_code == 500 and "secret" not in bad.text
        assert snapshot(tmp_path / "projects") == before
    ok(client.post(API + "/commit", json=body))
    other = ok(client.post(API + "/stage", files={"file": ("检测2024.csv", CSV)}))
    assert client.post(API + "/commit", json=selection(other)).status_code == 409
    ok(client.post(API + "/commit", json=selection(other, "改名后重试")))


@pytest.mark.parametrize("unsafe", ["../a.csv", "a/../../b.csv", "/a.csv", "C:\\abc.csv", "a\\..\\a.csv", "symlink"])
def test_archive_safety(unsafe, tmp_path):
    info = ZipInfo(unsafe)
    if unsafe == "symlink":
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
    m = batch.WorkspaceManager(tmp_path / "projects")
    with pytest.raises(batch.BatchImportError):
        batch.stage_batch(m, [("危险.zip", archive([(info, CSV)]))])
    assert not list(m.projects_root.glob("_staging/batch_*"))


def test_gbk_junk_nested_duplicates_bad_workbook_and_limits(tmp_path, monkeypatch):
    m = batch.WorkspaceManager(tmp_path / "projects")
    entries = [("abcd2024.csv", CSV), ("__MACOSX/test.csv", CSV), (".DS_Store", b"x"), ("a/~$b.xlsx", b"x"),
               ("other.zip", archive([("hidden.csv", CSV)])), ("a.docx", b"x"), ("broken.xlsx", b"bad"),
               ("a.csv", CSV)]
    raw = archive(entries).replace(b"abcd2024.csv", "云罗2024.csv".encode("gbk"))
    result = batch.stage_batch(m, [("工程.zip", raw)])
    assert [i["filename"] for i in result["items"]] == ["云罗2024.csv", "broken.xlsx"]
    assert result["items"][1]["role"] == "skip"
    reasons = [i["reason"] for i in result["skipped_files"]]
    assert len(reasons) == 3 and "非表格文档" in reasons[1]
    for key, cap in [("MAX_FILE_BYTES", 8), ("MAX_BATCH_BYTES", len(CSV)), ("MAX_FILES", 1)]:
        with monkeypatch.context() as patch:
            patch.setattr(batch, key, cap)
            with pytest.raises(batch.BatchImportError):
                batch.stage_batch(m, [("工程.zip", raw)])
    with monkeypatch.context() as patch:
        patch.setattr(batch, "MAX_BATCH_BYTES", len(CSV) * 2 + 10)
        with pytest.raises(batch.BatchImportError):
            batch.stage_batch(m, [("补.csv", CSV)], result["batch_token"])
    many = archive([(str(i) + ".csv", CSV) for i in range(batch.MAX_FILES + 1)])
    with pytest.raises(batch.BatchImportError, match=f"{batch.MAX_FILES} 个"):
        batch.stage_batch(m, [("过多.zip", many)])


def test_years_parquet_collision_and_digest(tmp_path):
    m = batch.WorkspaceManager(tmp_path / "projects")
    parquet = pd.DataFrame([ROW + [2023], ["G80", "A", 1000, 1100, 90, 2024]],
                           columns=HEADER + ["评定年份"]).to_parquet(index=False)
    data = batch.stage_batch(m, [("2020年.parquet", parquet), ("2022-2025.csv", CSV),
                                 ("2025.xlsx", book(调查2021=[HEADER, ROW], 双列=[HEADER + ["标准PCI"], ROW + [92]],
                                                  宽表=[["路线编码", "单元编号", "PCI2023", "2024年PCI"], ["G", "A", 90, 80]]))])
    observed, ambiguous, sheet, collision, wide = data["items"]
    assert observed["detected_years"] == [2023, 2024] and observed["suggested_year"] is None
    assert not ambiguous["recommended"] and ambiguous["suggested_year"] is None
    assert sheet["suggested_year"] == 2021 and not collision["recommended"]
    assert wide["detected_years"] == [2023, 2024] and wide["recommended"]
    body = selection(data) | {"items": [observed]}
    assert batch.precheck_batch(m, body)["years"] == [2023, 2024]
    folder = batch._folder(m, data["batch_token"])
    path = folder / observed["file_id"]
    path.chmod(0o600)
    path.write_bytes(b"different")
    with pytest.raises(batch.BatchImportError, match="核验失败"):
        batch.precheck_batch(m, body)
    path.unlink()
    path.symlink_to(tmp_path / "external")
    with pytest.raises(batch.BatchImportError):
        batch.precheck_batch(m, body)
    os.utime(folder, (time()-90000, time()-90000))
    batch.stage_batch(m, [("新.csv", CSV)])
    assert not folder.exists()


def test_grouped_asphalt_cement_flat_and_mqi(tmp_path):
    a = next(Path("data/raw/云罗").glob("*沥青*2024.xlsx"))
    c = next(Path("data/raw/广云").glob("*水泥*2024.xlsx"))
    mqi = next(Path("data/raw/云罗").glob("*MQI*2024.xlsx"))
    for original in (a, c, mqi):
        shutil.copyfile(original, tmp_path / original.name)
    asphalt, cement, summary = [tables.read_table(tmp_path / p.name) for p in (a, c, mqi)]
    assert tables.detect_role(asphalt) == tables.detect_role(cement) == "distress_detail"
    assert asphalt.attrs["grouped_distress_header"] and asphalt.attrs["source_rows"][0] == 6
    assert cement.attrs["grouped_distress_header"] and cement.attrs["source_rows"][0] == 5
    assert tables.detect_role(summary.columns) != "traffic"
    mapping = tables._mapping(asphalt, "distress_detail")
    for col in ("龟裂轻(㎡)", "块状裂缝重(㎡)", "纵裂轻(m)", "横裂重(m)", "坑槽轻(㎡)", "松散重(㎡)",
                "条状修补(纵裂)(m)", "条状修补(横裂)(m)", "块状修补(㎡)"):
        assert mapping[col].startswith("measured_value@ASPHALT_")
    assert not any("ASPHALT_" in v for v in tables._mapping(cement, "distress_detail").values())
    result = batch.stage_batch(batch.WorkspaceManager(tmp_path / "projects"), [(p.name, (tmp_path / p.name).read_bytes())
                                                                              for p in (a, c, mqi)])
    assert result["items"][1]["recommended"] and "MQI" in result["items"][2]["skip_reason"]
    assert any("CEMENT_" in v for v in result["items"][1]["mapping"].values())
    raw = book(原表=[HEADER, ROW, ["规范PCI破损计算权重"], ["修补后PCI破损计算权重注"], [], ROW])
    flat = tables.read_table(tables.Source("普通.xlsx", raw))
    assert not flat.attrs.get("grouped_distress_header") and flat.attrs["source_rows"] == [2, 3, 4, 6]


def test_yunluo_read_only_copy_end_to_end(tmp_path):
    copy = shutil.copytree("data/raw/云罗", tmp_path / "云罗")
    m = batch.WorkspaceManager(tmp_path / "projects")
    data = batch.stage_batch(m, [(p.name, p.read_bytes()) for p in sorted(copy.glob("*.xlsx"), reverse=True)])
    counts = Counter(i["role"] for i in data["items"])
    assert counts["inspection"] == counts["distress_detail"] == counts["skip"] == 6
    assert counts["structure"] == counts["section"] == counts["traffic"] == 1
    body = selection(data, "云罗")
    assert len(body["items"]) == 15
    before = snapshot(m.projects_root)
    checked = batch.precheck_batch(m, body)
    assert snapshot(m.projects_root) == before
    result = batch.commit_batch(m, body, publish_lock_ctx=nullcontext)
    assert result["years"] == list(range(2020, 2026)) and result["panel_rows"] == checked["panel_rows"]
    assert result["summary"] == checked["summary"] and result["summary"]["distress_matched_rows"] > 0
    assert result["project"]["source_file"].endswith("2020.xlsx")
    assert result["summary"]["appended_source_count"] == 5


def test_batch_dialog_in_memory_dom_and_csp():
    js = (UI / "batch_import_dialog.js").read_text()
    assert not re.search(r"""innerHTML|\.style\b|\bstyle\s*=|setAttribute\(\s*['"]style['"]""", js, re.I)
    assert 'openBatchImportDialog($("#onboard")' in (UI / "app.js").read_text()
    run_panel(r"""
        import { openBatchImportDialog } from "./app/agent_v6/batch_import_dialog.js";
        import { setHostToken } from "./app/agent_v6/project_dialogs.js";
        setHostToken("local");
        Object.assign(Element.prototype, {
          removeEventListener(key) { delete this.events[key]; },
          showModal() { this.open = true; }, close() { this.open = false; this.events.close(); },
          querySelector() { return root; }, click() { return this.events.click?.(); },
        });
        Object.defineProperties(Element.prototype, {
          childElementCount: { get() { return this.children.length; } },
          classList: { get() { return { add() {}, remove() {} }; } },
        });
        const dialog = new Element("dialog");
        const find = text => root.all().find(e => e.textContent === text);
        const inputs = type => root.all().filter(e => e.type === type);
        const file = n => new File(["fake" + n], "检测" + n + ".xlsx");
        let completed, commits = 0, calls = 0, removed = 0, finish;
        const makeItem = (f, i) => ({file_id:f.name, filename:f.name, sheet_name:"数据",
            recommended:true, role:"inspection", row_count:1, detected_years:[], suggested_year:2010+i,
            mapping:{路:"route_id", 起:"start_m", 止:"end_m", 指数:"pci_standard_t"},
            columns:["路","起","止","指数"], unit_hints:{起:"m", 止:"m"}, layout_signature:"same"});
        globalThis.fetch = async (url, opts) => {
          assert.equal(opts.headers["X-V6-Host-Token"], "local");
          let data = {};
          if (opts.method === "DELETE") { removed++; assert.ok(url.endsWith("/abc")); }
          else if (url.endsWith("/stage")) {
            const files = opts.body.getAll("files");
            assert.ok(files.length <= 8);
            if (calls === 1) assert.equal(opts.body.get("batch_token"), "abc");
            calls++;
            data = {batch_token:"abc", roles:{inspection:"主检测表", section:"路段基础信息表"},
              role_field_options:{inspection:[], section:[]}, skipped_files:[], items:files.map(makeItem)};
          } else if (url.endsWith("/precheck")) {
            const body = JSON.parse(opts.body);
            assert.equal(body.items.length, 9);
            assert.ok(body.items.every(i => i.unit_hints["起"] === "km"));
            assert.equal(body.items[1].as_of_year, 2011);
            data = {years:[2010,2011], routes:["G80"], unit_count:1, panel_rows:9, summary:{conflict_count:1,
              ambiguous_count:0}, warnings:[], table_results:[{filename:"主表", matched_rows:9, match_rate:1}]};
          } else if (url.endsWith("/commit")) {
            commits++;
            await new Promise(resolve => { finish = resolve; });
            data = {project_id:"p_1"};
          } else assert.fail(url);
          return {ok:true, json:async () => data};
        };
        openBatchImportDialog(dialog, id => { completed = id; });
        const [multiple, directory] = inputs("file");
        assert.ok(multiple.multiple && directory.multiple && "webkitdirectory" in directory.attrs);
        multiple.files = Array.from({length:501}, (_,i) => file(i));
        multiple.events.change();
        assert.equal(find("上传并识别").disabled, true);
        assert.ok(root.text().includes("超出 1 份"));
        find("清空").click();
        multiple.files = [...Array.from({length:9}, (_,i) => file(i)), new File(["x"], "说明.pdf")];
        multiple.events.change();
        assert.ok(root.text().includes("过滤 1 份"));
        await find("上传并识别").click();
        assert.equal(calls, 2);
        assert.equal(inputs("checkbox").length, 9);
        const details = root.all().find(e => e.tag === "details");
        details.open = true;
        details.events.toggle();
        const unit = details.all().find(e => e.attrs["aria-label"] === "起 单位");
        unit.value = "km"; unit.events.change();
        find("同步字段与单位到其余 8 份同表头表格").click();
        await find("试算预检").click();
        assert.ok(root.text().includes("预检未写入项目") && root.text().includes("100.0%"));
        const box = inputs("checkbox")[0];
        box.checked = false; box.events.change();
        assert.ok(find("一键创建项目").disabled && !root.text().includes("预检未写入项目"));
        find("全选就绪项").click();
        await find("试算预检").click();
        const done = find("一键创建项目").click();
        let blocked = false;
        dialog.events.cancel({preventDefault(){blocked = true;}});
        assert.ok(blocked && find("取消").disabled);
        finish(); await done;
        assert.equal(completed,"p_1"); assert.equal(commits,1); assert.equal(removed,0);
        openBatchImportDialog(dialog, () => {});
        const drop = root.all().find(e => e.events.drop);
        const groups = [[{isFile:true,name:"检测.xlsx",file:cb => cb(file(1))}],[]];
        const entry = {isDirectory:true,name:"云罗",createReader:() => ({readEntries:cb => cb(groups.shift())})};
        drop.events.drop({preventDefault(){},dataTransfer:{items:[{webkitGetAsEntry:() => entry}]}});
        await new Promise(resolve => setImmediate(resolve));
        assert.ok(root.text().includes("云罗/检测1.xlsx"));
        await find("上传并识别").click();
        find("取消").click();
        assert.equal(removed,1);
    """)


def test_zip_all_roles_single_workbook_and_local_case(client, tmp_path, monkeypatch):
    from test_supplemental_tables import INSPECTION, inspections
    from test_unified_5310_tables import HERE, LOCATION, MAINTENANCE
    first = inspections(2022)
    first[0] = [*INSPECTION, "检测日期"]
    first[1].append("2022-05-01")
    raw = book(首次=first, 后测=inspections(2025),
               情况=[[*LOCATION, "通车时间"], [*HERE, 2001]],
               结构=[[*LOCATION, "基层类型"], [*HERE, "刚性"]],
               车流=[[*LOCATION, "年份", "重车数量"], [*HERE, 2022, 50]],
               环境=[[*LOCATION, "观测年份", "气候区"], [*HERE, 2023, "多雨区"]],
               病害=[[*LOCATION, "评定年份", "龟裂轻(㎡)"], [*HERE, 2022, 3.5]],
               履历=[MAINTENANCE, [*HERE, 2023, "普通微表处", 1, "合同", 120, "参考报价"]])
    original = tables.load_workbook
    calls = []

    def opened(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(tables, "load_workbook", opened)
    data = ok(client.post(API + "/stage", files={"files": ("全套.zip", archive([("目录/实测.xlsx", raw)]))}))
    assert len(calls) == 1
    assert set(i["role"] for i in data["items"] if i["recommended"]) == set(batch.ROLES)
    created = ok(client.post(API + "/commit", json=selection(data)))
    assert len(calls) == 2
    assert created["supplemental_count"] == 6 and created["inspection_count"] == 2
    assert created["summary"]["local_case_count"] == 1
    root = tmp_path / "projects" / created["project_id"]
    assert pd.read_parquet(root / "panel.parquet").iloc[0].inspection_date == "2022-05-01"
    assert (root / "originals/实测.xlsx").read_bytes() == raw


def test_preview_rejects_paths_and_untrusted_fields(client):
    data = ok(client.post(API + "/stage", files={"file": ("普通.csv", CSV)}))
    body = dict(batch_token=data["batch_token"], file_id=data["items"][0]["file_id"], role="inspection")
    for change in [dict(sheet_name="/private/secret"), dict(file_id=None), dict(role=["inspection"])]:
        error = client.post(API + "/preview_item", json=body | change)
        assert error.status_code == 422 and "secret" not in error.text


def test_grouped_merged_excel_cells_preserve_coordinates():
    raw = book(病害=[
        ["路线编码", "起点桩号", "终点桩号", "检测年份", "裂缝类"],
        [None, None, None, None, "龟裂(㎡)"],
        [None, None, None, None, "轻", "中", "重"],
        [None, "规范PCI破损计算权重", None, None, .6, .8, 1],
        [None, "修补后PCI破损计算权重", None, None, .1, .1, .1],
        ["G", 1000, 1100, 2024, 0, 1, 2], [], ["G", 1100, 1200, 2024, 3, 4, 5]])
    frame = tables.read_table(tables.Source("分组.xlsx", raw))
    assert list(frame)[-3:] == ["龟裂轻(㎡)", "龟裂中(㎡)", "龟裂重(㎡)"]
    assert frame.attrs["source_rows"] == [6, 8]


def test_commit_rechecks_name_under_lock_and_keeps_token(tmp_path, monkeypatch):
    m = batch.WorkspaceManager(tmp_path / "projects")
    data = batch.stage_batch(m, [("检测2024.csv", CSV)])
    before = snapshot(m.projects_root)
    real = batch.project_management.available_name
    checked = []

    def name(manager, *args, **kwargs):
        if manager is m:
            checked.append(True)
            if len(checked) == 2:
                raise batch.project_management.ProjectConflict("项目名称已使用。")
        return real(manager, *args, **kwargs)

    monkeypatch.setattr(batch.project_management, "available_name", name)
    with pytest.raises(batch.project_management.ProjectConflict):
        batch.commit_batch(m, selection(data), publish_lock_ctx=nullcontext)
    assert len(checked) == 2 and snapshot(m.projects_root) == before
    assert batch.commit_batch(m, selection(data, "新区"), publish_lock_ctx=nullcontext)["years"] == [2024]


def test_bad_inspection_identifies_sheet_then_retries_without_upload(client):
    raw = book(合格2021=[HEADER, ROW], 错误2022=[HEADER, [*ROW[:-1], 150]])
    data = ok(client.post(API + "/stage", files={"file": ("分年.xlsx", raw)}))
    body = selection(data)
    error = client.post(API + "/precheck", json=body)
    assert error.status_code == 422 and "分年.xlsx / 错误2022" in error.json()["detail"]
    body["items"][1]["selected"] = False
    assert ok(client.post(API + "/commit", json=body))["years"] == [2021]


def test_zero_distress_grouped_year_skips_cleanly_and_hehuiguan_precheck_passes(tmp_path):
    copy = shutil.copytree("data/raw/河惠莞", tmp_path / "河惠莞")
    m = batch.WorkspaceManager(tmp_path / "projects")
    data = batch.stage_batch(m, [(p.name, p.read_bytes()) for p in sorted(copy.glob("*.xlsx"))])
    pci_2021 = next(i for i in data["items"] if "PCI-2021" in i["filename"])
    assert pci_2021["role"] == "skip" and "无非空实测病害" in pci_2021["skip_reason"]
    checked = batch.precheck_batch(m, selection(data, "河惠莞"))
    assert checked["years"] == list(range(2021, 2026))
    assert checked["inspection_count"] == 5 and checked["supplemental_count"] == 7
    assert checked["summary"]["distress_matched_rows"] > 0


def test_precheck_validates_blank_display_name(tmp_path):
    m = batch.WorkspaceManager(tmp_path / "projects")
    staged = batch.stage_batch(m, [("a.csv", CSV), ("dup.csv", CSV)])
    assert len(staged["items"]) == 1 and len(staged["skipped_files"]) == 1
    body = selection(staged, "   ")
    with pytest.raises(batch.BatchImportError, match="项目名称"):
        batch.precheck_batch(m, body)
