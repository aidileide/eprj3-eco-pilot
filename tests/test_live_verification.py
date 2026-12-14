"""Exercise real planning and rollback on copies, with a controllable editor."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge

BOARD = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-checked"


NETLIST = "PROTEL NETLIST 2.0\n" + "".join(
    f"[\nDESIGNATOR\n{ref}\n*\n]\n" for ref in ["J11", "J23", "R26", "R45", "R81"]
) + """(
VIN_5V
J11-1 CTRL-CTRL Passive
R81-1 RES-1 Input
)
(
GND
J11-2 CTRL-GND Passive
R26-1 RES-1 Input
J23-2 CTRL-GND Passive
R45-1 RES-1 Input
)
(
MON_OUT
R81-2 RES-2 Input
R26-2 RES-2 Input
J23-1 CTRL-CTRL Passive
R45-2 RES-2 Input
)
"""


class Editor:
    def __init__(self, fault):
        self.fault = fault

    def validate_files_dual(self, files):
        return ({p.resolve(): 0 for p in files}, {p.resolve(): 0 for p in files})

    def close_sessions_for_project(self, project_path):
        return 0

    def open_project(self, path, **kwargs):
        self.path = path.parent
        if self.fault == "offline":
            raise TimeoutError("no session")
        if self.fault == "wrong_path":
            return {"sessionId": "other", "path": "other.eprj3"}
        return {} if self.fault == "no_session" else {"sessionId": "active"}

    def run_sch_and_pcb_verification(self, sid, **kw):
        sch = dict(schDrcPassed=True, schDrcCount=0, netlistText=NETLIST)
        pcb = dict(hasPcb=True, imported=True, pcbDrcPassed=True, pcbDrcCount=0)
        if self.fault != "stale":
            saved = next((BOARD.parent / "LoadTap-verified").rglob("*.epcb2"))
            shutil.copyfile(saved, next(self.path.rglob("*.epcb2")))
        if self.fault == "empty":
            sch["netlistText"] = ""
        elif self.fault == "swapped":
            sch["netlistText"] = NETLIST.replace("R81-1 RES", "R81-2 RES").replace("R81-2 RES-2", "R81-1 RES-2")
        elif self.fault == "truncated":
            sch["netlistText"] = NETLIST.rstrip()[:-1]
        elif self.fault == "missing":
            pcb = dict(hasPcb=False)
        elif self.fault == "import":
            pcb["imported"] = False
        elif self.fault == "count":
            pcb["pcbDrcCount"] = 1
        elif self.fault == "string":
            sch["schDrcPassed"] = "false"
        elif self.fault == "uncounted":
            del sch["schDrcCount"]
        return {"sch": sch, "pcb": pcb}


@pytest.mark.parametrize("fault", [
    None, "offline", "no_session", "missing", "empty", "import", "count", "string", "uncounted", "no_cli",
    "stale", "wrong_path", "swapped", "truncated",
])
def test_requested_desktop_check_can_never_silently_pass(tmp_path, fault):
    runner = EcoMultiAgentOrchestrator(bridge=Editor(fault))
    if fault == "no_cli":
        runner.executor_agent.bridge = None
    result = runner.run(EcoRequest(
        project_dir=BOARD, work_dir=tmp_path / "work", instruction="将 R81 的电阻改为 9.1k。",
        target_designators=["R81"], live_eda=True, run_ai_review=False,
    ))
    assert result.plan.actions
    assert result.success is (fault is None)
    assert result.verification["code"] == ("ROLLED_BACK" if fault else "LIVE_VERIFIED")
    assert result.verification["title"] in result.report_markdown
    assert result.client_verify.format_status == ("SKIPPED" if fault == "no_cli" else "CHECKED")
    if fault in (None, "swapped", "truncated"):
        pins = next(a for a in result.electrical_audits if "Protel2" in a.check)
        assert pins.passed is (fault is None)
        assert "PROTEL NETLIST" not in result.model_dump_json()
        if fault == "swapped":
            assert result.client_verify.sch_netlist_parts == 5
            assert result.client_verify.netlist_check["mismatches"] == 2
            assert "R81-1" in pins.detail and "R81-2" in pins.detail
            assert result.client_verify.pcb_drc_passed and result.client_verify.sch_drc_passed
    if fault in (None, "stale"):
        readback = next(a for a in result.electrical_audits if "落盘复核" in a.check)
        assert readback.passed is (fault is None)
    if fault:
        assert result.rollback_verified
        original = next(BOARD.rglob("*.esch2"))
        assert (result.work_project_dir / original.relative_to(BOARD)).read_bytes() == original.read_bytes()
        pcb = next(BOARD.rglob("*.epcb2"))
        assert (result.work_project_dir / pcb.relative_to(BOARD)).read_bytes() == pcb.read_bytes()


def test_never_destroy_open_project_or_write_before_session_check(tmp_path):
    editor = Editor(None)
    work = shutil.copytree(BOARD, tmp_path / "open")
    editor.active_sessions_for_project = lambda path: ["existing"]
    editor.close_sessions_for_project = lambda path: pytest.fail("existing window must not be closed")
    original = next(work.rglob("*.esch2"))
    before = original.read_bytes()
    with pytest.raises(ValueError, match="已在桌面编辑器中打开"):
        EcoMultiAgentOrchestrator(bridge=editor).run(EcoRequest(
            project_dir=work, work_dir=work, instruction="将 R81 的电阻改为 9.1k。",
            target_designators=["R81"], live_eda=True, run_ai_review=False,
        ))
    assert original.read_bytes() == before


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required for editor script checks")
def test_editor_script_order_and_errors():
    bridge = object.__new__(LcedaCliBridge)
    commands = []

    def capture(sid, code, **options):
        commands.append(code)
        return {"projectId": "project"}

    bridge.invoke = capture
    bridge.activate = lambda: None
    bridge.run_sch_and_pcb_verification("test")
    assert len(commands) == 2
    js = r"""
const assert = require('node:assert/strict');
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
const scripts = JSON.parse(require('fs').readFileSync(0, 'utf8')).map(
  source => new AsyncFunction('eda', '__CLI__', source)
);
async function exercise(fault) {
  const calls = [];
  const fn = (tag, value) => async () => { calls.push(tag); return value; };
  const list = { getAll: fn('list', []) };
  const eda = {
    dmt_Project:{waitForReady:fn('tree',fault!=='tree'),getCurrentProjectInfo:async()=>({uuid:'project'})},
    sch_SourceDocument:{waitForPersistReady: async opts => {
      assert.equal(opts.projectId, 'project');
      calls.push('persist');
      return {ok:fault!=='persist'};
    }},
    dmt_Schematic:{getAllSchematicPagesInfo:async()=>[{uuid:'sch'}]},
    dmt_Pcb:{getAllPcbsInfo:async()=>[{uuid:'pcb'}]},
    dmt_EditorControl:{openDocument:fn('open','id'),waitForDocumentReady:fn('ready',fault!=='open')},
    sch_Document:{save:fn('save',fault!=='save'),
                  waitForAllDocsConsistent:fn('synced',{ok:fault!=='timeout' && fault!=='unavailable',timeout:fault==='timeout'})},
    sch_Drc:{check:async(...args)=>{ calls.push('drc'); return args[2]?[]:true; }},
    sch_ManufactureData:{getNetlistFile:fn('net',{text:async()=> 'DESIGNATOR\nR81'})},
    pcb_Document:{importChanges:fn('import',fault!=='import'),save:fn('pcbSave',fault!=='pcbSave')},
    pcb_Drc:{check:async(...args)=>{ calls.push('pcbDrc'); return args[2]?[]:true; }},
    pcb_PrimitivePour:list,pcb_PrimitiveComponent:list,pcb_PrimitiveLine:list,pcb_PrimitiveVia:list,
  };
  const exec = async () => {for(const script of scripts) await script(eda,{args:{
    projectId:fault==='switch'?'other':'project', importToPcb:true, rebuildPours:false
  }})};
  if (fault) {
    await assert.rejects(exec);
    assert(!calls.includes('pcbDrc'));
    if (!['switch','import','pcbSave'].includes(fault)) assert(!calls.includes('drc'));
    if (fault==='switch') assert(!calls.includes('import'));
  } else {
    await exec();
    assert.deepEqual(calls.filter(x=>x!=='list'),
      ['tree','open','ready','save','synced','persist','drc','drc','net','open','ready','import','pcbSave','pcbDrc','pcbDrc']);
  }
}
(async()=>{for (const fault of [null,'tree','timeout','unavailable','open','save','persist','switch','import','pcbSave']) await exercise(fault)})()
  .catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run([shutil.which("node"), "-e", js], input=json.dumps(commands), text=True,
                   check=True, timeout=30)


@pytest.mark.parametrize("keep", [True, False])
def test_session_lifetime_on_invoke_failure(keep):
    bridge = object.__new__(LcedaCliBridge)
    closed = []

    def fail(*args, **kwargs):
        raise TimeoutError("sync")

    bridge.invoke = fail
    bridge.session_close = lambda sid, destroy: closed.append(sid)
    with pytest.raises(TimeoutError, match="sync"):
        bridge.run_sch_and_pcb_verification("test", keep_open=keep)
    assert closed == ([] if keep else ["test"])


def test_read_only_synchronizes_without_saving_or_importing():
    bridge = object.__new__(LcedaCliBridge)
    calls = []
    bridge.invoke = lambda sid, code, **kw: calls.append((code, kw)) or {"projectId": "x"}
    bridge.activate = lambda: None
    bridge.run_sch_and_pcb_verification("test", import_to_pcb=False, rebuild_pours=False, read_only=True)
    (sch, _), (pcb, options) = calls
    assert "waitForAllDocsConsistent" in sch and "getNetlistFile" in sch
    assert ".save()" not in sch + pcb and "waitForPersistReady" not in sch
    assert options["args"] == {"projectId": "x", "importToPcb": False, "rebuildPours": False}
    with pytest.raises(ValueError, match="只读"):
        bridge.run_sch_and_pcb_verification("test", read_only=True)


def test_protel_physical_pad_duplicates_and_net_conflict():
    from eprj3_eco_pilot.netlist import compare_protel_pins
    from eprj3_eco_pilot.parser import load_project

    board = load_project(BOARD)
    pad = next(p for p in board.pad_nets if p.designator == "J11" and p.pad_num == "2")
    board.pad_nets.append(pad.model_copy(update={"pad_elem_id": "copy"}))
    report = compare_protel_pins(board, "\ufeff" + NETLIST.replace("\n", "\r\n"))
    assert report["pins_match"] and report["pcb_pads"] == 11 and report["matched"] == 10
    board.pad_nets[-1].net_name = "MON_OUT"
    report = compare_protel_pins(board, NETLIST)
    assert not report["pins_match"] and report["mismatches"] == 1
    assert report["examples"] == [{"pin": "J11-2", "schematic": "GND", "pcb": ["GND", "MON_OUT"]}]
    board.pad_nets[-1].component_id = "other"
    with pytest.raises(ValueError, match="不唯一"):
        compare_protel_pins(board, NETLIST)


@pytest.mark.parametrize("text", [
    NETLIST.replace("MON_OUT", "信号\ufffd"), NETLIST.replace("J23-1", "J23-\ufffd"),
    "DESIGNATOR\nR81\n", NETLIST.split("(")[0], NETLIST.rstrip()[:-1],
    NETLIST.replace("J11-2", "J11-1"), NETLIST.replace("J11-1", "J404-2"),
    NETLIST.replace("VIN_5V", "GND"), NETLIST.replace("R81-2 RES-2 Input", "("),
])
def test_invalid_protel_is_not_an_empty_pass(text):
    from eprj3_eco_pilot.netlist import compare_protel_pins
    from eprj3_eco_pilot.parser import load_project

    with pytest.raises(ValueError):
        compare_protel_pins(load_project(BOARD), text)


def test_cli_handles_long_utf8_netlist_and_fails_before_import_on_truncation():
    from urllib.parse import quote
    from eprj3_eco_pilot.cli_bridge import LcedaCliError

    bridge = object.__new__(LcedaCliBridge)
    bridge.activate = lambda: None
    data = ("温度传感器 + 3.3V ±1% 🟢\r\n" * 5000) + NETLIST
    units = len(data.encode("utf-16-le")) // 2
    calls = []

    def invoke(sid, code, **kw):
        calls.append(code)
        if "getNetlistFile" in code:
            assert "encodeURIComponent(netText)" in code
            return dict(projectId="test", netlistEncoded=quote(data, safe=""), netlistLen=units)
        return {"hasPcb": True}

    bridge.invoke = invoke
    result = bridge.run_sch_and_pcb_verification("test")
    assert result["sch"]["netlistText"] == data and "netlistEncoded" not in result["sch"]
    calls.clear()
    units += 1
    with pytest.raises(LcedaCliError, match="长度不符"):
        bridge.run_sch_and_pcb_verification("test")
    assert len(calls) == 1


def _board_with_four_shield_pads():
    from eprj3_eco_pilot.parser import load_project

    board = load_project(BOARD)
    pad = next(p for p in board.pad_nets if p.designator == "J11" and p.pad_num == "2")
    for idx in range(1, 4):
        board.pad_nets.append(pad.model_copy(update={"pad_elem_id": f"shield_{idx}"}))
    return board


def test_protel_same_pin_multipad_4_to_4_passes():
    from eprj3_eco_pilot.netlist import compare_protel_pins

    board = _board_with_four_shield_pads()
    net_4 = NETLIST.replace("J11-2 CTRL-GND Passive", "\n".join(["J11-2 CTRL-GND Passive"] * 4))
    report = compare_protel_pins(board, net_4)
    assert report["pins_match"] is True
    assert report["pcb_pads"] == 13
    assert report["matched"] == 10


def test_protel_same_pin_multipad_count_mismatch_rejected():
    from eprj3_eco_pilot.netlist import compare_protel_pins
    from eprj3_eco_pilot.parser import load_project

    net_4 = NETLIST.replace("J11-2 CTRL-GND Passive", "\n".join(["J11-2 CTRL-GND Passive"] * 4))
    # 4:3 缺焊盘拦截
    board_3 = _board_with_four_shield_pads()
    board_3.pad_nets.pop()
    with pytest.raises(ValueError, match="独立实体焊盘数不符"):
        compare_protel_pins(board_3, net_4)

    # 2:1 同网重复篡改拦截
    net_2 = NETLIST.replace("J11-2 CTRL-GND Passive", "J11-2 CTRL-GND Passive\nJ11-2 CTRL-GND Passive")
    with pytest.raises(ValueError, match="独立实体焊盘数不符"):
        compare_protel_pins(load_project(BOARD), net_2)


def test_protel_same_pin_same_net_different_row_text_rejected():
    from eprj3_eco_pilot.netlist import compare_protel_pins

    board = _board_with_four_shield_pads()
    net_diff_row = NETLIST.replace(
        "J11-2 CTRL-GND Passive",
        "\n".join(["J11-2 CTRL-GND Passive"] * 3 + ["J11-2 CTRL-GND Input"]),
    )
    with pytest.raises(ValueError, match="行定义不一致"):
        compare_protel_pins(board, net_diff_row)


def test_protel_duplicate_pcb_pad_elem_id_rejected():
    from eprj3_eco_pilot.netlist import compare_protel_pins
    from eprj3_eco_pilot.parser import load_project

    board = load_project(BOARD)
    pad = next(p for p in board.pad_nets if p.designator == "J11" and p.pad_num == "2")
    board.pad_nets.append(pad.model_copy())
    with pytest.raises(ValueError, match="实体标识缺失或重复"):
        compare_protel_pins(board, NETLIST)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required for editor script checks")
def test_multi_pcb_selects_primary_board_not_empty_bezel():
    from eprj3_eco_pilot.cli_bridge import resolve_primary_pcb_target
    from eprj3_eco_pilot.models import ProjectModel

    # 1) 校验 resolve_primary_pcb_target 从 profile.pcbs 精确提取主 PCB UUID 与标题
    proj = ProjectModel(
        root_dir=Path("."),
        name="multi",
        pcb_files=[Path("pcb/PCB1.epcb2")],
        index_data={
            "profile": {
                "pcbs": {
                    "bezel-uuid": {"uuid": "bezel-uuid", "title": "外壳挡板"},
                    "main-uuid": {"uuid": "main-uuid", "title": "PCB1"},
                }
            }
        },
    )
    assert resolve_primary_pcb_target(proj) == ("main-uuid", "PCB1")

    # 2) 校验 JS 在 pcbs[0] 为空挡板、pcbs[1] 为主板时，无论是否传入 preferred 参数都能精准选中主板
    bridge = object.__new__(LcedaCliBridge)
    captured = []

    def capture(sid, code, **options):
        captured.append((code, options.get("args")))
        return {"projectId": "project"}

    bridge.invoke = capture
    bridge.activate = lambda: None
    bridge.run_sch_and_pcb_verification(
        "test",
        import_to_pcb=False,
        rebuild_pours=False,
        read_only=True,
        preferred_pcb_uuid="main-uuid",
        preferred_pcb_title="PCB1",
    )
    (_, _), (pcb_script, pcb_args) = captured
    assert pcb_args == {
        "importToPcb": False,
        "rebuildPours": False,
        "projectId": "project",
        "preferredPcbUuid": "main-uuid",
        "preferredPcbTitle": "PCB1",
    }

    js = r"""
const assert = require('node:assert/strict');
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
const source = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const fn = new AsyncFunction('eda', '__CLI__', source);

async function runCase(args, pcbsOrder) {
  let active = null;
  const opened = [];
  const drcOn = [];
  const data = {
    'bezel-uuid': { comps: [], lines: [], vias: [], pours: [] },
    'main-uuid': { comps: Array(92).fill({}), lines: Array(622).fill({}), vias: Array(217).fill({}), pours: Array(5).fill({}) },
  };
  const eda = {
    dmt_Project: { getCurrentProjectInfo: async () => ({ uuid: 'project' }) },
    dmt_Pcb: { getAllPcbsInfo: async () => pcbsOrder },
    dmt_EditorControl: {
      openDocument: async uuid => { active = uuid; opened.push(uuid); return 'tab-' + uuid; },
      waitForDocumentReady: async () => true,
      zoomToBoardOutline: async () => true,
    },
    pcb_PrimitiveComponent: { getAll: async () => data[active].comps },
    pcb_PrimitiveLine: { getAll: async () => data[active].lines },
    pcb_PrimitiveVia: { getAll: async () => data[active].vias },
    pcb_PrimitivePour: { getAll: async () => data[active].pours },
    pcb_Drc: { check: async (...a) => { drcOn.push(active); return a[2] ? [] : true; } },
  };
  const res = await fn(eda, { args: Object.assign({ projectId: 'project', importToPcb: false, rebuildPours: false }, args) });
  return { res, opened, drcOn };
}

(async () => {
  const bezelFirst = [
    { uuid: 'bezel-uuid', title: '外壳挡板' },
    { uuid: 'main-uuid', title: 'PCB1' },
  ];
  const mainFirst = [
    { uuid: 'main-uuid', title: 'PCB1' },
    { uuid: 'bezel-uuid', title: '外壳挡板' },
  ];
  await assert.rejects(runCase({preferredPcbUuid: 'gone', preferredPcbTitle: 'PCB1'}, bezelFirst), /UUID/);
  await assert.rejects(runCase({preferredPcbUuid: 'gone'}, mainFirst.slice(0,1)), /UUID/);
  await assert.rejects(runCase({preferredPcbTitle: 'PCB1', importToPcb: true}, bezelFirst), /UUID/);
  await assert.rejects(runCase({preferredPcbTitle: 'PCB1'}, bezelFirst.map(p => ({...p, title:'PCB1'}))), /标题/);
  // 场景 A: 显式传入 preferredPcbUuid，直接打开主板（不碰空挡板）
  const a = await runCase({ preferredPcbUuid: 'main-uuid', preferredPcbTitle: 'PCB1' }, bezelFirst);
  assert.equal(a.res.pcbUuid, 'main-uuid');
  assert.equal(a.res.pcbTitle, 'PCB1');
  assert.equal(a.res.stats.comps, 92);
  assert.deepEqual(a.opened, ['main-uuid']);
  assert.deepEqual(a.drcOn, ['main-uuid', 'main-uuid']);

  // 场景 B: 仅传入 preferredPcbTitle
  const b = await runCase({ preferredPcbTitle: 'PCB1' }, bezelFirst);
  assert.equal(b.res.pcbUuid, 'main-uuid');
  assert.deepEqual(b.opened, ['main-uuid']);

  // 场景 C: 未传 preferred 参数，pcbs[0] 为空挡板、pcbs[1] 为主板，回退择优精准选中主板
  const c = await runCase({}, bezelFirst);
  assert.equal(c.res.pcbUuid, 'main-uuid');
  assert.equal(c.res.pcbTitle, 'PCB1');
  assert.equal(c.res.stats.comps, 92);
  assert.deepEqual(c.drcOn, ['main-uuid', 'main-uuid']);

  // 场景 D: 未传 preferred 参数，pcbs[0] 为主板、pcbs[1] 为空挡板，遍历后切回主板执行 DRC
  const d = await runCase({}, mainFirst);
  assert.equal(d.res.pcbUuid, 'main-uuid');
  assert.equal(d.res.stats.comps, 92);
  assert.deepEqual(d.opened, ['main-uuid', 'bezel-uuid', 'main-uuid']);
  assert.deepEqual(d.drcOn, ['main-uuid', 'main-uuid']);
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    subprocess.run([shutil.which("node"), "-e", js], input=json.dumps(pcb_script), text=True, check=True, timeout=30)


@pytest.mark.parametrize("reverse_order", [False, True])
def test_static_pcb_uuid_takes_precedence_over_another_boards_title(reverse_order):
    from types import SimpleNamespace

    from eprj3_eco_pilot.cli_bridge import resolve_primary_pcb_target

    entries = [
        {"uuid": "cover", "title": "main-id"},
        {"uuid": "main-id", "title": "Controller"},
    ]
    if reverse_order:
        entries.reverse()
    project = SimpleNamespace(
        pcb_files=[Path("pcb/main-id.epcb2")],
        index_data={"profile": {"pcbs": {entry["uuid"]: entry for entry in entries}}},
    )
    assert resolve_primary_pcb_target(project) == ("main-id", "Controller")
