"""Build the single-file desktop launcher with .NET Framework and an official Python runtime."""
import hashlib,io,os,subprocess,urllib.request,zipfile
from pathlib import Path
src=Path(__file__).resolve().parent
out=src/'build'
out.mkdir(exist_ok=True)
name='python-3.14.11-embed-amd64.zip'
runtime=out/name
if not runtime.exists():
    with urllib.request.urlopen('https://www.python.org/ftp/python/3.14.11/'+name,timeout=60) as r:
        raw=r.read(15_000_000)
    if hashlib.sha256(raw).hexdigest()!='52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964':
        raise ValueError('Python download mismatch')
    runtime.write_bytes(raw)
if hashlib.sha256(runtime.read_bytes()).hexdigest()!='52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964':
    raise ValueError('Python runtime mismatch')
payload=out/'VoiceLab.payload.zip'
with zipfile.ZipFile(runtime) as official, zipfile.ZipFile(payload,'w') as bundle:
    def add(filename,data):
        z=zipfile.ZipInfo(filename,date_time=(2026,1,1,0,0,0))
        z.compress_type=zipfile.ZIP_DEFLATED
        bundle.writestr(z,data)
    for info in official.infolist():
        add(info.filename,official.read(info))
    for filename in ['studio.py','index.html','components.py','assets.json','NOTICE.txt']:
        add(filename,(src/filename).read_bytes())
compiler=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
exe=out/'VoiceLab.exe'
subprocess.run([str(compiler),'/nologo','/target:winexe','/optimize+','/platform:x64','/codepage:65001',
                '/reference:System.IO.Compression.dll','/reference:System.Windows.Forms.dll',
                '/resource:build/VoiceLab.payload.zip,Payload','/out:build/VoiceLab.exe','Launcher.cs'],cwd=src,check=True)
print(exe.name,exe.stat().st_size,hashlib.sha256(exe.read_bytes()).hexdigest())
