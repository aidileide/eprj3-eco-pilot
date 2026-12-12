"""Exercise real planning and rollback on copies, with a controllable editor."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge

BOARD = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-checked"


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
        sch = dict(schDrcPassed=True, schDrcCount=0, netlistText="DESIGNATOR\nR81\n")
        pcb = dict(hasPcb=True, imported=True, pcbDrcPassed=True, pcbDrcCount=0)
        if self.fault != "stale":
            saved = next((BOARD.parent / "LoadTap-verified").rglob("*.epcb2"))
            shutil.copyfile(saved, next(self.path.rglob("*.epcb2")))
        if self.fault == "empty":
            sch["netlistText"] = ""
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
    "stale", "wrong_path",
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
