"""Download pinned Voicebox/CUDA and Qwen files into VoiceLab's private runtime."""
from pathlib import Path
import ctypes, hashlib, http.client, json, os, shutil, sys, tarfile, threading, time
from urllib import request, error

ASSETS = json.loads(Path(__file__).with_name('assets.json').read_text('utf-8'))
RELEASE = 'https://github.com/jamiepine/voicebox/releases/download/v0.7.3/'
MODEL = 'Qwen3-TTS-12Hz-0.6B-Base'
REV = ASSETS['revision']
HUB = 'https://huggingface.co/Qwen/' + MODEL + '/resolve/' + REV + '/'
ENGINE = 'voicebox-server-cuda.exe'
BINARY_SHA = '32f7dca094f28d9f975353550fe70f08f833c58bfc2cbe7db3196c4c892d3d00'
MIB = 1024**2

class Paused(Exception):
    pass

def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

def verified(path, spec):
    return path.is_file() and path.stat().st_size == spec[0] and sha(path) == spec[1]

def has_device():
    try:
        # Only load from System32, never from Downloads or the working directory.
        cuda = ctypes.WinDLL("nvcuda.dll", winmode=0x800)
        count = ctypes.c_int()
        return cuda.cuInit(0)==0 and cuda.cuDeviceGetCount(ctypes.byref(count))==0 and count.value>0
    except (OSError, AttributeError):
        return False

class SecureRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith('https://'):
            raise RuntimeError('Сервер предложил незащищённое подключение.')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def transfer(uri, dst, spec, report, stop):
    """Resume interrupted writes. Never promote a partial or unverified download."""
    dst.parent.mkdir(parents=True,exist_ok=True)
    total, checksum = spec
    if verified(dst,spec):
        report(total)
        return
    tmp = dst.with_name(dst.name+'.partial')
    opener = request.build_opener(SecureRedirect())
    for attempt in range(5):
        if stop.is_set(): raise Paused()
        pos = tmp.stat().st_size if tmp.exists() else 0
        if pos > total: tmp.unlink(); pos = 0
        try:
            while pos < total:
                head = {'User-Agent':'VoiceLab/1.0', 'Accept-Encoding':'identity'}
                if pos or total>128*MIB:
                    head['Range'] = f'bytes={pos}-{min(total,pos+128*MIB)-1}'
                with opener.open(request.Request(uri,headers=head),timeout=45) as src:
                    if src.status==206:
                        if not src.headers.get('Content-Range','').startswith(f'bytes {pos}-'):
                            raise OSError('range')
                    elif src.status==200:
                        pos=0
                    else: raise OSError('response')
                    before=pos
                    with tmp.open('ab' if pos else 'wb') as out:
                        while True:
                            if stop.is_set(): raise Paused()
                            chunk=src.read(MIB)
                            if not chunk: break
                            if pos+len(chunk)>total: raise OSError('length')
                            out.write(chunk)
                            pos+=len(chunk)
                            report(pos)
                    if before==pos: raise OSError('empty response')
            if sha(tmp) != checksum:
                tmp.unlink()
                raise RuntimeError('Файл не прошёл проверку SHA-256. Нажми «Продолжить» для повторной загрузки.')
            tmp.replace(dst)
            return
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc,error.HTTPError):
                if exc.code==416 and tmp.is_file(): tmp.unlink()
                exc.close()
            if isinstance(exc,PermissionError) or getattr(exc,'errno',0)==28: raise
            if attempt==4:
                host='GitHub' if uri.startswith(RELEASE) else 'Hugging Face'
                reason=('HTTP '+str(exc.code)) if isinstance(exc,error.HTTPError) else 'соединение прервано'
                raise RuntimeError(f'{host} · {dst.name} · {reason}. Проверь интернет и доступ к сайту.') from None
            if stop.wait(2+attempt*2): raise Paused()

def model_dir(hub,size='0.6B'):
    return hub / ('models--Qwen--Qwen3-TTS-12Hz-'+size+'-Base')

def has_model(hub,size='0.6B'):
    base = model_dir(hub,size)
    try:
        ref=(base/'refs/main').read_text('ascii').strip()
        if len(ref)!=40 or any(c not in 'abcdef0123456789' for c in ref): return False
        snap=base/'snapshots'/ref
        for name,(length,_) in ASSETS['model'].items():
            f=snap/name
            if not f.is_file() or f.stat().st_size==0: return False
            if ref==REV and f.stat().st_size!=length: return False
        return True
    except (OSError,ValueError):
        return False

class Installer:
    def __init__(self, base):
        self.base=base
        self.cache=base/'downloads'
        self.runtime=base/'voicebox-0.7.3-cu128'
        self.hub=base/'hub'
        self.stop=threading.Event()
        self.status={}
        self.total=sum(length for group in ('model','engine') for length,_ in ASSETS[group].values())
        self.done=0
        self.lock=threading.Lock()

    def installed(self):
        try:
            return (self.runtime/'cuda-libs.json').is_file() and (self.runtime/'_internal').is_dir() and \
                (self.runtime/'ready.txt').read_text('ascii')==BINARY_SHA and sha(self.runtime/ENGINE)==BINARY_SHA
        except (OSError,ValueError):
            return False

    def progress(self,stage,extra=0,mode='running'):
        self.status=dict(stage=stage,mode=mode,done=self.done+extra,total=self.total)

    def download(self,uri,path,spec,label):
        self.progress(label)
        transfer(uri,path,spec,lambda amount:self.progress(label,amount),self.stop)
        self.done+=spec[0]

    def _engine(self):
        spec=ASSETS['engine']
        self.cache.mkdir(parents=True,exist_ok=True)
        for name in sorted(spec,reverse=True):
            self.download(RELEASE+name,self.cache/name,spec[name],
                          'Скачиваю Voicebox' if name.startswith('voicebox') else 'Скачиваю библиотеки NVIDIA')
        stage=self.base/'engine.partial'
        stage.mkdir(exist_ok=True)
        parts=sorted(self.cache/n for n in spec if n.startswith('cuda-'))
        libs=self.cache/'cuda.tar.gz'
        self.progress('Собираю библиотеки NVIDIA')
        with libs.open('wb') as out:
            for part in parts:
                with part.open('rb') as stream:
                    shutil.copyfileobj(stream,out,4*MIB)
        core=next(self.cache/n for n in spec if n.startswith('voicebox'))
        for archive,label in [(core,'Распаковываю Voicebox'),(libs,'Распаковываю библиотеки NVIDIA')]:
            self.progress(label)
            with tarfile.open(archive,mode='r:gz') as tar:
                for item in tar:
                    if self.stop.is_set(): raise Paused()
                    if not (item.isfile() or item.isdir()): raise RuntimeError('Неожиданный тип файла в архиве.')
                    tar.extract(item,stage,filter='data')
        if sha(stage/ENGINE)!=BINARY_SHA or not (stage/'_internal').is_dir():
            raise RuntimeError('Неверная версия движка. Повтори установку.')
        (stage/'cuda-libs.json').write_text('{"version":"cu128-v1"}','ascii')
        (stage/'ready.txt').write_text(BINARY_SHA,'ascii')
        if self.runtime.exists():
            self.runtime.rename(self.base/('engine-backup-'+str(time.time_ns())))
        stage.rename(self.runtime)
        for temp in (core,libs,*parts): temp.unlink(missing_ok=True)

    def _model(self):
        repo=model_dir(self.hub)
        snap=repo/'snapshots'/REV
        for name,spec in ASSETS['model'].items():
            self.download(HUB+name,snap/name,spec,'Скачиваю голосовую модель Qwen3-TTS')
        (repo/'refs').mkdir(exist_ok=True)
        (repo/'refs/main').write_text(REV,'ascii')
        if not has_model(self.hub): raise RuntimeError('Загрузка модели не завершена.')

    def install(self):
        self.done=0
        self.progress('Проверяю место на диске')
        ready=self.installed()
        need=3_000_000_000 if ready else 12_000_000_000
        # Include reusable partial downloads in the space check.
        reserved=sum(p.stat().st_size for folder in (self.cache,self.hub,self.base/'engine.partial')
                     for p in folder.rglob('*') if p.is_file())
        if shutil.disk_usage(self.base).free+reserved<need:
            raise RuntimeError(f'Освободи ещё {(need-reserved-shutil.disk_usage(self.base).free)/1e9:.1f} ГБ на диске с программой.')
        if ready: self.done+=sum(x[0] for x in ASSETS['engine'].values())
        else: self._engine()
        self._model()
        self.progress('Запускаю студию')
