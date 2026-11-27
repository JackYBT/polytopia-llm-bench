"""Local scripted stand-in for the Anthropic Messages API (tests and $0 probes only).

Point Claude Code at it with ANTHROPIC_BASE_URL. It records request BODIES only (never
headers) and answers each /v1/messages call with the next scripted assistant message.
"""
import json
import threading
import http.server

class FakeAnthropic:
    def __init__(self,script):
        """script: list of steps, or a function(body)->step. A step is
        {'content':[{'type':'text','text':..}|{'type':'tool_use','name':..,'input':{..}}],'stop_reason':..,'usage':{..},'model':..}"""
        self.script=script if callable(script) else list(script);self.bodies=[];self.lock=threading.Lock()
        owner=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):self.send_response(404);self.end_headers()
            def do_POST(self):
                body=self.rfile.read(int(self.headers.get('content-length',0)))
                if not self.path.startswith('/v1/messages') or 'count_tokens' in self.path:
                    self.send_response(404);self.end_headers();return
                with owner.lock:
                    request=json.loads(body);owner.bodies.append(request)
                    if callable(owner.script):step=owner.script(request)
                    else:step=owner.script.pop(0) if owner.script else {'content':[{'type':'text','text':'(script exhausted)'}]}
                    step={'model':request.get('model'),**step}
                self.send_response(200);self.send_header('content-type','text/event-stream');self.end_headers()
                for event,data in owner.events(step,len(owner.bodies)):
                    self.wfile.write(f'event: {event}\ndata: {json.dumps(data)}\n\n'.encode());self.wfile.flush()
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.url=f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    @staticmethod
    def events(step:dict,number:int):
        usage={'input_tokens':10,'cache_creation_input_tokens':0,'cache_read_input_tokens':1000,'output_tokens':0,**(step.get('usage') or {})}
        output=usage.pop('output_tokens') or 5
        yield 'message_start',{'type':'message_start','message':{'id':f'msg_fake_{number}','type':'message','role':'assistant','model':step.get('model','fake'),'content':[],
                                                                 'stop_reason':None,'stop_sequence':None,'usage':{**usage,'output_tokens':1}}}
        has_tool=False
        for index,block in enumerate(step['content']):
            if block['type']=='text':
                yield 'content_block_start',{'type':'content_block_start','index':index,'content_block':{'type':'text','text':''}}
                yield 'content_block_delta',{'type':'content_block_delta','index':index,'delta':{'type':'text_delta','text':block['text']}}
            else:
                has_tool=True
                yield 'content_block_start',{'type':'content_block_start','index':index,'content_block':{'type':'tool_use','id':f'toolu_fake_{number}_{index}','name':block['name'],'input':{}}}
                yield 'content_block_delta',{'type':'content_block_delta','index':index,'delta':{'type':'input_json_delta','partial_json':json.dumps(block['input'])}}
            yield 'content_block_stop',{'type':'content_block_stop','index':index}
        stop=step.get('stop_reason') or ('tool_use' if has_tool else 'end_turn')
        yield 'message_delta',{'type':'message_delta','delta':{'stop_reason':stop,'stop_sequence':None},'usage':{'output_tokens':output}}
        yield 'message_stop',{'type':'message_stop'}

    def close(self):self.server.shutdown();self.server.server_close()
