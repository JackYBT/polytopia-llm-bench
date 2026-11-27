"""Scripted local OpenAI Responses endpoint (SSE) for offline Codex app-server bridge tests: $0, localhost only.

``script(body)`` returns one step: ``{'calls':[(name,arguments)], 'text':str, 'output_tokens':int, 'reasoning_tokens':int,
'status':int}``. Every request body is kept in ``bodies`` (headers are never stored).
"""
from __future__ import annotations
import http.server
import json
import threading

class FakeResponses:
    def __init__(self,script):
        self.script=script;self.bodies=[];fake=self
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version='HTTP/1.1'
            def log_message(self,*args):pass
            def do_GET(self):
                self.send_response(404);self.send_header('content-length','0');self.end_headers()
            def do_POST(self):
                raw=self.rfile.read(int(self.headers.get('content-length',0)))
                try:body=json.loads(raw)
                except ValueError:body={'unparsed':len(raw)}
                fake.bodies.append(body);number=len(fake.bodies)
                step=fake.script(body) or {}
                if step.get('status',200)!=200:
                    data=json.dumps({'error':{'message':'scripted failure','type':'invalid_request_error'}}).encode()
                    self.send_response(step['status']);self.send_header('content-type','application/json');self.send_header('content-length',str(len(data)));self.end_headers();self.wfile.write(data);return
                payload=b''.join(FakeResponses.events(step,number))
                self.send_response(200);self.send_header('content-type','text/event-stream');self.send_header('content-length',str(len(payload)));self.end_headers()
                self.wfile.write(payload)
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.url=f'http://127.0.0.1:{self.server.server_address[1]}/v1'

    @staticmethod
    def events(step:dict,number:int):
        def sse(kind,data):
            data={'type':kind,**data};return f'event: {kind}\ndata: {json.dumps(data)}\n\n'.encode()
        rid=f'resp_fake_{number}'
        yield sse('response.created',{'response':{'id':rid}})
        output=[]
        if step.get('text'):
            output.append({'type':'message','role':'assistant','id':f'msg_{number}','content':[{'type':'output_text','text':step['text'],'annotations':[]}]})
        for index,(name,arguments) in enumerate(step.get('calls') or []):
            output.append({'type':'function_call','id':f'fc_{number}_{index}','call_id':f'call_{number}_{index}','name':name,
                           'arguments':arguments if isinstance(arguments,str) else json.dumps(arguments)})
        for item in output:yield sse('response.output_item.done',{'item':item})
        reasoning=step.get('reasoning_tokens',7);out=step.get('output_tokens',40)
        usage={'input_tokens':step.get('input_tokens',1000),'input_tokens_details':{'cached_tokens':step.get('cached_tokens',0)},
               'output_tokens':out,'output_tokens_details':{'reasoning_tokens':reasoning},'total_tokens':step.get('input_tokens',1000)+out}
        yield sse('response.completed',{'response':{'id':rid,'usage':usage}})

    def close(self):self.server.shutdown();self.server.server_close()
