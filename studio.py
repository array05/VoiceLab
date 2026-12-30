"""Local voice studio. First run can fetch pinned dependencies with permission."""
import base64, datetime, io, json, os, re, secrets, subprocess, sys, threading, time
import urllib.request as url, urllib.error as errors, wave, webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CODE = Path(__file__).resolve().parent
sys.path.insert(0,str(CODE))
import components
BASE = Path(os.environ["LOCALAPPDATA"]) / "VoiceLab"
OUT = BASE / "Треки"
LOGS = BASE / "logs"
installer = components.Installer(BASE/'runtime')
GPU = installer.runtime / components.ENGINE
DATA = BASE / "Личные данные"
PORT = 17520
import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1",0))
    ENGINE_PORT = str(sock.getsockname()[1])
VB = "http://127.0.0.1:"+ENGINE_PORT
ADDR = f"127.0.0.1:{PORT}"
SITE = "http://" + ADDR
KEY = secrets.token_urlsafe(32)
HTTP = url.build_opener(url.ProxyHandler({}))
alive = time.monotonic()
render_lock = threading.Lock()
backend_proc = None
startup = ''
loaded_size = None
starting = threading.Lock()
SIZES = ('0.6B','1.7B')
closing = threading.Event()

def initialize(download=False):
    global startup,alive
    try:
        if not components.has_device():
            installer.progress("Не найдена NVIDIA с поддержкой CUDA. Проверь видеокарту и драйвер NVIDIA.",mode='device')
            return
        if download:
            installer.install()
        elif not (installer.installed() and components.has_model(installer.hub)):
            installer.progress('Установи компоненты для синтеза речи',mode='waiting')
            return
        installer.progress('Запускаю Voicebox',mode='loading')
        ensure_backend()
        if startup:
            installer.progress(startup,mode='failure')
        else:
            installer.status={}
    except components.Paused:
        installer.progress('Загрузка приостановлена',mode='paused')
    except Exception as exc:
        import traceback
        (LOGS/'install.log').write_text(traceback.format_exc(),encoding='utf-8')
        msg=str(exc) if isinstance(exc,RuntimeError) else 'Не удалось установить компоненты. Проверь свободное место и доступ к папке. Подробнее в logs/install.log.'
        installer.progress(msg,mode='failure')
    finally:
        alive=time.monotonic()
        installer.lock.release()

def begin(download=False):
    if not installer.lock.acquire(False): return
    installer.stop.clear()
    installer.progress('Проверяю компоненты',mode='loading')
    threading.Thread(target=initialize,args=(download,),daemon=True).start()
def vb(route, payload=None, *, raw=False, mime="application/json", method=None, timeout=120):
    if isinstance(payload,dict):
        payload = json.dumps(payload,ensure_ascii=False).encode()
    try:
        req = url.Request(VB+route, data=payload, headers={"Content-Type":mime}, method=method)
        with HTTP.open(req, timeout=timeout) as r:
            return r.read() if raw else json.load(r)
    except errors.HTTPError as e:
        msg = e.read().decode(errors='replace')
        try: msg = str(json.loads(msg).get('detail',msg))
        except ValueError: pass
        raise ValueError(msg[:350]) from e

def check_backend():
    return vb("/",timeout=3).get('message','').lower() == "voicebox api"

def ensure_backend():
    with starting:
        _start_backend()

def _start_backend():
    global backend_proc, startup, loaded_size
    startup = ''
    try:
        try:
            if check_backend() and backend_proc and backend_proc.poll() is None: return
            raise ValueError("Порт занят. Перезапусти VoiceLab.")
        except errors.URLError: pass
        if not GPU.exists() or not (GPU.parent / "cuda-libs.json").exists():
            raise ValueError("Не все файлы установлены. Перезапусти VoiceLab.")
        env = dict(os.environ,HF_HUB_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',
                   HF_HUB_CACHE=str(installer.hub),HF_HOME=str(installer.hub.parent),
                   HUGGINGFACE_HUB_CACHE=str(installer.hub),TRANSFORMERS_CACHE=str(installer.hub),
                   TRANSFORMERS_OFFLINE='1',PYTHONUTF8='1',DO_NOT_TRACK='1')
        loaded_size = None
        with (LOGS / "voicebox.log").open('wb') as out:
            backend_proc = subprocess.Popen([str(GPU),'--host','127.0.0.1','--port',ENGINE_PORT,
                '--data-dir',str(DATA),'--parent-pid',str(os.getpid())],cwd=GPU.parent,env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,stdout=out,stderr=subprocess.STDOUT)
        for _ in range(150):
            time.sleep(1)
            try:
                if check_backend(): return
            except (OSError,ValueError): pass
            if backend_proc.poll() is not None: break
        if backend_proc.poll() is None: backend_proc.terminate()
        raise RuntimeError("Не удалось запустить Voicebox. Проверь драйвер NVIDIA и logs/voicebox.log.")
    except Exception as e: startup = str(e)

def prepare_engine(size):
    """Release the old model's process before allocating another one on an 8 GB GPU."""
    global loaded_size
    with starting:
        owned = backend_proc is not None
        if owned and backend_proc.poll() is None and loaded_size and loaded_size != size:
            vb('/shutdown',{},timeout=4)
            backend_proc.wait(timeout=30)
        if owned and backend_proc.poll() is not None:
            _start_backend()
        if startup: raise RuntimeError(startup)
        loaded_size = size

def new_profile(audio, transcript, name):
    profile = vb('/profiles',dict(name=name, language='ru',voice_type='cloned',default_engine='qwen'))
    pid = profile['id']
    boundary = 'sample'+secrets.token_hex(16)
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="reference_text"\r\n\r\n'
            f'{transcript}\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sample.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n').encode()+audio+f'\r\n--{boundary}--\r\n'.encode()
    try: vb(f'/profiles/{pid}/samples',body,mime='multipart/form-data; boundary='+boundary)
    except Exception:
        try: vb('/profiles/'+pid,method='DELETE')
        except Exception: pass
        raise
    return pid

def render(pid,text,size):
    if not re.fullmatch('[a-fA-F0-9-]{36}',pid) or size not in SIZES: raise ValueError("Проверь профиль и модель.")
    if not 1 <= len(text) <= 6000: raise ValueError("Вставь текст длиной до 6000 символов.")
    prepare_engine(size)
    task = vb('/generate',dict(profile_id=pid,text=text,language='ru',engine='qwen',
                               model_size=size,normalize=True,max_chunk_chars=260,crossfade_ms=25))
    start = time.monotonic()
    while task['status'] not in ['completed','failed','cancelled','error','canceled']:
        if time.monotonic()-start > 3600: raise ValueError('Превышено время ожидания. Проверь историю Voicebox.')
        time.sleep(1)
        task = vb('/history/'+task['id'])
    if task['status'] != 'completed':
        raise ValueError((task.get('error') or 'Озвучка остановлена.')[:400])
    result=vb('/history/'+task['id']+'/export-audio',raw=True)
    with wave.open(io.BytesIO(result)) as wav:
        if wav.getnframes()<500: raise ValueError("Пустая аудиодорожка.")
    return result,task['id']

def available_models():
    return [s for s in SIZES if components.has_model(installer.hub,s)]

def state():
    setup=installer.status
    if setup: return dict(ok=False,message=setup['stage'],setup=setup)
    try:
        if not backend_proc or backend_proc.poll() is not None or not check_backend(): raise RuntimeError("Проверь запуск Voicebox.")
        info=vb('/system/accelerator',timeout=4)
        gpu='CUDA ('+info['selected_name']+')' if info.get('selected')=='cuda' else info.get('selected_name') or 'CPU'
        profiles=[{'id':p['id'],'name':p['name']} for p in vb('/profiles',timeout=6)
                  if p.get('voice_type')=='cloned' and p.get('language')=='ru' and p.get('sample_count',0)>0]
        return dict(ok=True,gpu=gpu,profiles=profiles,sizes=available_models())
    except Exception:
        if backend_proc is not None and backend_proc.poll() is not None and not starting.locked() and not startup:
            threading.Thread(target=ensure_backend,daemon=True).start()
        return dict(ok=False,message=startup or "Запускаю Voicebox…")

def save_output(data,size):
    filename=datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')+'_'+size+'_'+secrets.token_hex(2)+'.wav'
    (OUT/filename).write_bytes(data)
    return filename

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,data,ctype='application/json',status=200):
        if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; media-src 'self' blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        try: self.wfile.write(data)
        except OSError: pass
    def allowed(self):
        return (self.headers.get('Host')==ADDR and self.headers.get('Origin',SITE)==SITE
                and self.headers.get('Sec-Fetch-Site','same-origin') in ['none','same-origin'])
    def do_GET(self):
        global alive
        if not self.allowed(): return self.reply({},status=403)
        if self.path=='/favicon.ico':
            return self.reply(b'','image/x-icon',204)
        if self.path=='/':
            alive=time.monotonic()
            return self.reply((CODE/'index.html').read_text('utf-8').replace('__TOKEN__',KEY).encode(),'text/html; charset=utf-8')
        if self.path=='/ping':
            alive=time.monotonic()
            return self.reply({'studio':'VoiceLab','version':'1.0.0'})
        if self.path=='/status' and self.headers.get("X-Lab")==KEY:
            alive=time.monotonic()
            return self.reply(state())
        if re.fullmatch(r'/audio/[0-9_-]+_(?:0\.6B|1\.7B)_[0-9a-f]{4}\.wav',self.path):
            file=OUT/self.path[7:]
            if file.is_file(): return self.reply(file.read_bytes(),'audio/wav')
        self.reply({},status=404)
    def do_POST(self):
        global alive
        if not self.allowed() or self.headers.get("X-Lab")!=KEY: return self.reply({},status=403)
        alive=time.monotonic()
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0<=length<=25_000_000: raise ValueError("Файл слишком большой. Выбери запись до 24 МБ.")
            data=self.rfile.read(length)
            if self.path=='/install':
                mode=installer.status.get('mode')
                if mode in ('waiting','paused','failure','device'): begin(mode!='device')
                return self.reply({})
            if self.path=='/pause':
                if installer.status.get('mode')=='running': installer.stop.set()
                return self.reply({})
            if self.path=='/close':
                if installer.lock.locked() or render_lock.locked():
                    raise ValueError('Приостанови установку или дождись завершения озвучки.')
                closing.set()
                return self.reply({})
            if self.path=='/files':
                os.startfile(str(BASE))
                return self.reply({})
            if self.path=='/folder':
                os.startfile(str(OUT))
                return self.reply({})
            if not backend_proc or backend_proc.poll() is not None or not check_backend(): raise RuntimeError("Voicebox ещё запускается.")
            req=json.loads(data)
            if self.path=='/profile':
                audio=base64.b64decode(req['wav'],validate=True)
                with wave.open(io.BytesIO(audio)) as w:
                    if w.getnchannels()!=1 or w.getsampwidth()!=2 or not 3<=w.getnframes()/w.getframerate()<=30:
                        raise ValueError("Запиши от 3 до 30 секунд голоса.")
                name=req['name'].strip()
                transcript=req['transcript'].strip()
                if not name or not transcript: raise ValueError('Нужны название голоса и точный текст записи.')
                return self.reply({'id':new_profile(audio,transcript,name)})
            if self.path=='/render':
                if req['size'] not in available_models(): raise ValueError("Эта модель ещё не загружена.")
                if not render_lock.acquire(False): raise ValueError("Дождись окончания предыдущей озвучки.")
                try:
                    wav,_=render(req['id'],req['text'].strip(),req['size'])
                    return self.reply({'file':save_output(wav,req['size'])})
                finally: render_lock.release()
            self.reply({},status=404)
        except (ConnectionError, errors.URLError, TimeoutError):
            self.reply({'error':'Движок не ответил. Дождись зелёной точки и повтори с моделью 0.6B.'},status=503)
        except Exception as e: self.reply({'error':str(e)[:450]},status=400)

def open_ui():
    webbrowser.open(SITE+'/')

def run():
    print("VoiceLab - "+SITE+"/  (Ctrl+C to stop)")
    for path in [LOGS,OUT,DATA,installer.base]: path.mkdir(parents=True,exist_ok=True)
    # Windows SO_REUSEADDR otherwise lets a second launcher steal HTTP requests.
    ThreadingHTTPServer.allow_reuse_address = False
    ThreadingHTTPServer.allow_reuse_port = False
    try:
        with HTTP.open(SITE+'/ping',timeout=2) as response:
            if json.load(response).get('version')=='1.0.0':
                if '--hidden' not in sys.argv: open_ui()
                return
    except (OSError,ValueError): pass
    try: server=ThreadingHTTPServer(('127.0.0.1',PORT),Handler)
    except OSError:
        with HTTP.open(SITE+'/ping',timeout=3) as response:
            if json.load(response).get('studio')=='VoiceLab': open_ui()
        return
    begin()
    if '--hidden' not in sys.argv: open_ui()
    server.timeout=1
    try:
        while not closing.is_set() and (time.monotonic()-alive<600 or render_lock.locked() or installer.lock.locked()): server.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if backend_proc and backend_proc.poll() is None:
            try: vb('/shutdown',{},timeout=3)
            except Exception: pass

if __name__=='__main__':
    try: run()
    except Exception:
        import traceback
        traceback.print_exc()
        if BASE.is_dir(): (BASE/'launch.log').write_text(traceback.format_exc(),encoding='utf-8')
        if '--hidden' not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,"Не удалось открыть студию. Проверь папку %LOCALAPPDATA%\\VoiceLab и порт 17520.","VoiceLab",16)
        sys.exit(1)
