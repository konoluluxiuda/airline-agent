"""Private single-request Unix protocol, never a general Docker RPC or model tool."""
import base64
import json
import os
from pathlib import Path
import socket
import struct
import time
from .parsing import ParseRejected, parse_document

MAX_REQUEST = 350000
MAX_RESPONSE = 1048576
ERRORS = {'parser_busy','parser_infrastructure_unavailable','parser_timeout','parser_output_limit',
          'parser_resource_or_execution_failure','invalid_text','invalid_filename','unsupported_format',
          'document_size_limit','invalid_parser_result','invalid_request'}


def receive(stream, maximum):
    deadline = time.monotonic() + (stream.gettimeout() or 10)
    def exactly(size):
        parts = bytearray()
        while len(parts) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0: raise TimeoutError('packet_deadline')
            stream.settimeout(remaining)
            part = stream.recv(min(size-len(parts),65536))
            if not part: raise ValueError('truncated_packet')
            parts.extend(part)
        return bytes(parts)
    size = struct.unpack('!I',exactly(4))[0]
    if not 0 < size <= maximum: raise ValueError('packet_limit')
    return json.loads(exactly(size))


def send(stream, value, maximum):
    packet = json.dumps(value, ensure_ascii=False).encode()
    if len(packet)>maximum: raise ValueError('packet_limit')
    stream.sendall(struct.pack('!I',len(packet))+packet)


def remote_parse(path, content, *, filename):
    try:
        with socket.socket(socket.AF_UNIX) as stream:
            stream.settimeout(25)
            stream.connect(str(path))
            send(stream,{'content':base64.b64encode(content).decode(),'filename':filename},MAX_REQUEST)
            response=receive(stream,MAX_RESPONSE)
        if set(response)=={'error'} and response['error'] in ERRORS:
            raise ParseRejected(response['error'])
        if set(response)!={'result'} or not isinstance(response['result'],dict):
            raise ValueError('invalid_reply')
        return response['result']
    except (OSError,ValueError,TypeError,KeyError):
        raise ParseRejected('parser_infrastructure_unavailable') from None


def serve(path):
    path=Path(path)
    if path.parent.stat().st_mode & 0o077: raise ValueError('private_socket_directory_required')
    if path.exists() or path.is_symlink():
        # Launcher owns a per-state directory; never follow or replace a regular file.
        import stat
        if not stat.S_ISSOCK(path.lstat().st_mode): raise ValueError('socket_path_occupied')
        path.unlink()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path)); path.chmod(0o600); server.listen(4)
        try:
            while True:
                stream,_=server.accept()
                with stream:
                    # No TCP, no inherited token, only this host UID's private mount.
                    _,uid,_=struct.unpack('3i',stream.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                    if uid!=os.getuid(): continue
                    stream.settimeout(10)
                    try:
                        request=receive(stream,MAX_REQUEST)
                        if not isinstance(request,dict) or set(request)!={'content','filename'}:
                            raise ValueError('invalid_request')
                        content=base64.b64decode(request['content'],validate=True)
                        result=parse_document(content,filename=request['filename'])
                        response={'result':result}
                    except ParseRejected as error:
                        response={'error':str(error) if str(error) in ERRORS else 'parser_infrastructure_unavailable'}
                    except (OSError,ValueError,TypeError,KeyError,RecursionError):
                        response={'error':'invalid_request'}
                    try:
                        stream.settimeout(10)
                        send(stream,response,MAX_RESPONSE)
                    except (OSError,ValueError): pass
        finally:
            path.unlink(missing_ok=True)
