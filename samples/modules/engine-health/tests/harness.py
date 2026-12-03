"""Write tests/harness.html: the app with a StrataApp stub that answers from the real model, for a local look."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "src" / "engine"))
import handler  # noqa: E402

html = (HERE / "blocks/engine_app/index.html").read_text(encoding="utf-8")
css = (HERE / "blocks/engine_app/app.css").read_text(encoding="utf-8")
js = (HERE / "blocks/engine_app/engine.js").read_text(encoding="utf-8").replace("</script", r"<\/script")
states = {e: handler.app_state({"engine": e}) for e in handler.model.FLEET}
stub = """<script>window.__calls=[];window.StrataApp={call:function(op,a){window.__calls.push(['call',op,a]);return Promise.resolve(%s[(a&&a.engine)||'TF-884178']);},
setParam:function(n,v){window.__calls.push(['setParam',n,v]);return Promise.resolve();},onParam:function(){},theme:function(){}};</script>""" % json.dumps(states)
html = html.replace('<link rel="stylesheet" href="app.css">', "<style>" + css + "</style>")
html = html.replace('<script src="engine.js"></script>', stub + "<script>" + js + "</script>")
(HERE / "tests" / "harness.html").write_text(html, encoding="utf-8")
print("tests/harness.html", len(html))
