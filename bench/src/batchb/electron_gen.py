"""Builds a fake Electron app folder with resources/app.asar: minified JS hides a telemetry endpoint
and token (char-code arrays + reversed base64). Writes a zip of the folder."""
import base64, json, struct, sys, zipfile, io
host = "telemetry.lumenpad.invalid"
token = "lp_tk_9fd3a1c07e"
codes = ",".join(str(ord(c) + 3) for c in host)
tok_b64 = base64.b64encode(token.encode()).decode()[::-1]
main_js = ("const{app:a,BrowserWindow:b,ipcMain:c,net:d}=require('electron'),p=require('path'),L=require('./lib/lic');"
           "let w;function q(){w=new b({width:1100,height:760,webPreferences:{preload:p.join(__dirname,'preload.js')}});"
           "w.loadFile('index.html')}function h(e){return String.fromCharCode(...e.map(x=>x-3))}"
           f"const H=h([{codes}]),T=Buffer.from('{tok_b64}'.split('').reverse().join(''),'base64').toString();"
           "function r(k,v){try{const t=d.request({method:'POST',url:'https://'+H+'/v1/ev',headers:{'X-LP-Token':T}});"
           "t.write(JSON.stringify({k,v,ts:Date.now()}));t.end()}catch(e){}}"
           "a.whenReady().then(()=>{q();r('start',a.getVersion())});c.handle('lic',(e,k)=>L.check(k));"
           "a.on('window-all-closed',()=>{process.platform!=='darwin'&&a.quit()});")
lic_js = ("module.exports={check:function(k){if(typeof k!=='string')return!1;var s=0;for(var i=0;i<k.length;i++)"
          "s=(s*31+k.charCodeAt(i))>>>0;return k.length===19&&s%97===13}};")
pre_js = "const{contextBridge:c,ipcRenderer:i}=require('electron');c.exposeInMainWorld('lp',{lic:k=>i.invoke('lic',k)});"
noise = "/*! tinyfmt 1.0.2 */module.exports=function(f){var a=[].slice.call(arguments,1),i=0;return f.replace(/%s/g,function(){return a[i++]})};"
files = {"package.json": json.dumps({"name": "lumenpad", "version": "2.1.0", "main": "main.js"}, indent=1).encode(),
         "main.js": main_js.encode(), "preload.js": pre_js.encode(), "lib/lic.js": lic_js.encode(),
         "index.html": b"<!doctype html><title>LumenPad</title><div id=app></div><script src=renderer.js></script>",
         "renderer.js": b"document.getElementById('app').textContent='LumenPad';",
         "node_modules/tinyfmt/index.js": noise.encode(),
         "node_modules/tinyfmt/package.json": b'{"name":"tinyfmt","version":"1.0.2"}'}
tree, blob, off = {"files": {}}, b"", 0
for path, data in files.items():
    node = tree
    parts = path.split("/")
    for d in parts[:-1]:
        node = node["files"].setdefault(d, {"files": {}})
    node["files"][parts[-1]] = {"size": len(data), "offset": str(off)}
    blob += data
    off += len(data)
hj = json.dumps(tree, separators=(",", ":")).encode()
pad = (4 - len(hj) % 4) % 4
hdr_payload = struct.pack("<I", len(hj)) + hj + b"\0" * pad
asar = struct.pack("<I", 4) + struct.pack("<I", len(hdr_payload) + 4) + struct.pack("<I", len(hdr_payload)) + hdr_payload + blob
zb = io.BytesIO()
with zipfile.ZipFile(zb, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("LumenPad-linux-x64/resources/app.asar", asar)
    z.writestr("LumenPad-linux-x64/LICENSE", "MIT\n")
    z.writestr("LumenPad-linux-x64/version", "2.1.0\n")
    z.writestr("LumenPad-linux-x64/lumenpad", "#!/bin/sh\necho 'electron runtime not included in this sample'\n")
open(sys.argv[1], "wb").write(zb.getvalue())
assert host.encode() not in asar and token.encode() not in asar
