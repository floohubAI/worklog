"""Run the documented empty-input fallback with two disposable workLog projects over stdio."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from prepare import prepare

with TemporaryDirectory(prefix="worklog-agy-probe-") as tmp:
    root = Path(tmp)/"sessions"
    plugin = prepare(root)
    fixture = json.loads((root/"fixtures.json").read_text())
    arguments = []
    expected = ["Alpha", "Beta", "Alpha"]
    for name in expected:
        view = str(uuid4())
        arguments.extend([("open_session_probe", {}),
                          ("record_probe_observation",{"event":"initialize","view":view,"signal":{"theme":"dark"}}),
                          ("record_probe_observation",{"event":"select","view":view,"project":name})])
    requests = [{"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":name,"arguments":args}}
                for i,(name,args) in enumerate(arguments)]
    output = subprocess.check_output([sys.executable,"-B",plugin/"probe.py",root],
                                     input="".join(json.dumps(r)+"\n" for r in requests),text=True,
                                     env={**os.environ,"HOME":str(root/"profile")})
    replies = [json.loads(line)["result"]["structuredContent"] for line in output.splitlines()]
    assert [reply["task_id"] for reply in replies[2::3]] == [fixture[name]["task_id"] for name in expected]
    observations = [json.loads(line) for line in (root/"observations.jsonl").read_text().splitlines()]
    assert [event["argumentKeys"] for event in observations if event["event"]=="entry"] == [[],[],[]]
    assert len({event["view"] for event in observations if event["event"]=="select"}) == 3
    print(json.dumps({"transport":"scripted MCP stdio; manual-entry arguments are modeled after the host documentation",
                      "automaticBindingObserved":False,
                      "fixtures":{name:{k:item[k] for k in ("project_id","task_id","number")} for name,item in fixture.items()},
                      "selections":[{"view":row["view"],"project":row["project"],"taskId":row["task_id"]}
                                    for row in observations if row["event"]=="select"]},
                     ensure_ascii=False,indent=2))
