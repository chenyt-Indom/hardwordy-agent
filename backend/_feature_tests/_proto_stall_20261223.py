
import os, sys, tempfile, threading, time
ROOT = r"D:\local-multimodal-src"
sys.path.insert(0, ROOT)
os.environ["HARWORDY_SANDBOX_DATA"] = tempfile.mkdtemp(prefix="hw_stall_proto_")
from backend import collab_room as cr, subagent as sa, deepseek_client as ds

sa._STALL_SEC = 6
print("gen:", cr.room_gen())
cr.upsert_member("组长X", role="中层领导", task="等组员", gen=cr.room_gen(), group="G1", lead="主智能体", tier="lead")
print("is_lead:", bool(sa.caller_is_lead({"subagent": {"name": "组长X"}}, "组长X")))

board = {}
board["lead-1"] = {"id": "lead-1", "name": "组长X", "state": "run", "t": time.time(), "role": "中层领导"}
sa._STAFF["board"] = board
evs, lives = [], []
ctx = {"ds_key": "sk-test", "subagent": {"id": "lead-1", "name": "组长X"},
       "subagent_board": board, "emit_ui": evs.append, "emit_live": lives.append, "history": []}

def fake(messages, model, api_key, tools, executor, **kw):
    txt = str((messages or [{}])[-1].get("content") or "")
    sp = str(kw.get("system_prompt") or "")
    if "监督员" in sp or "质检员" in sp:
        yield ("content", '{"pass": true, "score": 9, "issues": [], "confidence": 0.9, "cannot_verify": [], "rigor": "ok"}')
        return
    if "慢慢查A" in txt:
        time.sleep(0.5); yield ("thinking", "x"*200); time.sleep(0.5)
        yield ("content", "结论A：查到了"); return
    if "慢慢查B" in txt:
        for i in range(3):
            time.sleep(0.4); yield ("thinking", "y"*200)
        yield ("content", "结论B：也查到了"); return
    yield ("content", "疑似别的调用:" + str(len(txt)))

ds.chat_stream_with_tools = fake
args = {"tasks": [{"name": "组员A", "role": "研究员", "task": "慢慢查A：一件事", "deliverable": "要点"},
                  {"name": "组员B", "role": "研究员", "task": "慢慢查B：另一件", "deliverable": "要点"}],
        "review": {"max_rounds": 1, "criteria": "要点齐全"}}
t0 = time.time()
out = sa.run(args, ctx, [])
print("elapsed %.1f" % (time.time()-t0))
print("OUT>>>", out[:1200])
print("board lead t delta:", board["lead-1"]["t"] - t0, "aborted:", sa.is_aborted("组长X"))
print("evtypes:", [e.get("type") for e in evs][:20])
