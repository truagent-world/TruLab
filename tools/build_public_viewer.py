"""Build a static trace viewer with a scrubbed trace; does not publish anything."""
from pathlib import Path
import argparse,json,re,shutil

def build(source, destination, trace, redact=()):
    if source.resolve() == destination.resolve():
        raise ValueError('Export destination must not overwrite the viewer source')
    destination.mkdir(parents=True,exist_ok=True)
    counts={"redacted_fields":0,"scrubbed_strings":0}
    sensitive={"api_key","apikey","api-key","password","authorization","access_token","refresh_token","secret","token","cookie","set-cookie"}
    def scrub(value):
        if isinstance(value,dict):
            result={}
            for key,item in value.items():
                if key.lower() in sensitive:
                    result[key]="[REDACTED]";counts["redacted_fields"]+=1
                else:result[key]=scrub(item)
            return result
        if isinstance(value,list):return [scrub(v) for v in value]
        if not isinstance(value,str):return value
        cleaned=re.sub(r"/Users/[^/\s\"']+", "/workspace", value)
        cleaned=re.sub(r"/home/[^/\s\"']+", "/workspace", cleaned)
        cleaned=re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[REDACTED]", cleaned)
        cleaned=re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~-]+", "Bearer [REDACTED]", cleaned)
        cleaned=re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", "[EMAIL]", cleaned)
        for identity in redact:
            if identity:cleaned=cleaned.replace(identity,"[LOCAL_IDENTITY]")
        if cleaned!=value:counts["scrubbed_strings"]+=1
        return cleaned
    data=scrub(json.loads(trace.read_text()))
    for name in ['styles.css','trace-model.js','app.js','THIRD_PARTY_NOTICES.md']:
        shutil.copyfile(source/name,destination/name)
    (destination/'vendor').mkdir(exist_ok=True)
    shutil.copyfile(source/'vendor/DSH-MAZE-LICENSE',destination/'vendor/DSH-MAZE-LICENSE')
    page=(source/'index.html').read_text().replace('href="/styles.css"','href="./styles.css"').replace('src="/trace-model.js"','src="./trace-model.js"').replace('src="/app.js"','src="./app.js"')
    page=page.replace('Local Analysis','Public Run Example').replace('Loading local run records…','Loading run records…')
    page=page.replace('<header>','<p class="note">Historical run snapshot · local paths and credential fields were scrubbed. Imported files are parsed only in this browser.</p><header>',1)
    page=page.replace('<html ', '<html data-trace-url="./trace.json" ', 1)
    (destination/'index.html').write_text(page)
    app=(destination/'app.js').read_text().replace("fetch('/trace.json')","fetch('./trace.json')").replace('System, message, and readable dsh records were merged automatically. Refresh the page to read the latest snapshot.','Public historical snapshot: system, channel messages, and dsh records are merged; this is not a live run.')
    (destination/'app.js').write_text(app)
    (destination/'trace.json').write_text(json.dumps(data,ensure_ascii=False,separators=(',',':'))+'\n')
    return {**counts,"events":len(data.get('events',[])),"bytes":(destination/'trace.json').stat().st_size}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--trace',type=Path,required=True)
    p.add_argument('--dest',type=Path,default=Path('artifacts/public-viewer'))
    p.add_argument('--redact',action='append',default=[],help='Local identity to remove from embedded command/output text; repeat as needed')
    args=p.parse_args()
    print(json.dumps(build(Path(__file__).resolve().parents[1]/'frontend/viewer',args.dest,args.trace,args.redact),ensure_ascii=False))
