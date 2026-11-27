"""Fresh OS-sandboxed worker; stdin contains public observation and code ONLY.

V6 workspace mode (request has "workspace"): the model's own files arrive as a tar (base64), are extracted into
./ws (the working directory of the code), the code or a saved script runs with its output captured, and the
whole ./ws comes back as a tar in one marked result line. The read-only public files (../game, ../logs) are
staged BEFORE this process starts by a different owner (root in limited_worker on Modal; the referee user plus a
write-only-./ws Seatbelt profile in python_tool locally), so this process can read but never change them. The referee validates every returned workspace
(size, entry count, regular files/directories only); a bad one is discarded, never partially applied.
"""
import json
import sys
import bench_engine
REQUEST_PATH=globals().get('REQUEST_PATH')   # set by limited_worker after root staged the request
if REQUEST_PATH:
    with open(REQUEST_PATH) as handle:request=json.load(handle)
else:request=json.load(sys.stdin)
observation=request['observation']
if request.get('post_game') is True and observation['global']['current_player'] != observation['viewer']:
    # The final public view belongs to the losing seat, whose turn is over.
    # Notes still run; never construct an active-player simulation from it.
    class PostGameView:
        def player_view(self):return json.dumps(observation)
        def legal_moves(self):return '[]'
        def apply(self,index):raise ValueError('no moves are available after the game')
    view_game=PostGameView()
else:
    view_game=bench_engine.ViewGame(json.dumps(observation))
if 'workspace' not in request:
    exec(compile(request['code'],'<player-code>','exec'),{'__name__':'__main__','observation':observation,'game':view_game,'json':json,'bench_engine':bench_engine})
    raise SystemExit
import base64,contextlib,io,os,tarfile,traceback
MARK='\x00V6RESULT\x00'
OUTPUT_LIMIT=65536
root=os.getcwd();ws=os.path.join(root,'ws')
real_stdout=sys.stdout

class Bounded(io.StringIO):
    def write(self,text):
        if self.tell()<OUTPUT_LIMIT:super().write(text[:OUTPUT_LIMIT-self.tell()])
        return len(text)

def safe_members(archive):
    for member in archive.getmembers():
        name=member.name
        if name.startswith('/') or '..' in name.split('/') or not (member.isfile() or member.isdir()):
            raise ValueError('workspace archive entry refused')
        yield member

def pack(directory):
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode='w') as archive:
        for base,dirs,files in os.walk(directory):
            dirs.sort()
            for name in sorted(dirs)+sorted(files):
                path=os.path.join(base,name);relative=os.path.relpath(path,directory)
                if os.path.islink(path):continue   # links never leave the sandbox
                info=archive.gettarinfo(path,arcname=relative);info.mtime=0;info.uid=info.gid=0;info.uname=info.gname=''
                if info.isfile():
                    with open(path,'rb') as handle:archive.addfile(info,handle)
                elif info.isdir():archive.addfile(info)
    return base64.b64encode(buffer.getvalue()).decode()

if request.get('readonly'):raise ValueError('read-only files must be staged before the worker starts')
os.makedirs(ws,exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(base64.b64decode(request['workspace'])),mode='r') as archive:
    archive.extractall(ws,members=safe_members(archive))
os.chdir(ws)
out,err=Bounded(),Bounded();code=0
try:
    if request.get('script') is not None:
        script=request['script']
        if script.startswith('/') or '..' in script.split('/'):raise ValueError('script path must stay inside the workspace')
        with open(script) as handle:source,filename=handle.read(),script
    else:source,filename=request['code'],'<player-code>'
    with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
        try:exec(compile(source,filename,'exec'),{'__name__':'__main__','__file__':filename,'observation':observation,'game':view_game,'json':json,'bench_engine':bench_engine})
        except SystemExit as stop:code=stop.code if isinstance(stop.code,int) else (0 if stop.code is None else 1)
except BaseException:
    code=1;err.write(traceback.format_exc()[-4000:])
os.chdir(root)
real_stdout.write(MARK+json.dumps({'exit_code':code,'stdout':out.getvalue(),'stderr':err.getvalue(),'workspace':pack(ws)})+'\n')
real_stdout.flush()
