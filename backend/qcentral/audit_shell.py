"""Ephemeral Bash command markers and an incremental PTY marker decoder."""
import base64
import json
import re
import shlex


def shell_command(nonce):
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", nonce):
        raise ValueError("Invalid audit nonce")
    marker = "\x1b]777;QCAUDIT;" + nonce + ";"
    helper = (
        "import sys,re,os,json,base64;"
        "line=sys.stdin.read().removesuffix('\\n');"
        "line=re.sub(r'^\\s*[0-9]+[* ]? ', '', line, count=1);"
        "value=json.dumps({'command':line,'cwd':os.getcwd()},ensure_ascii=False).encode();"
        "sys.stdout.write(" + repr(marker) + "+base64.b64encode(value).decode()+'\\x07')"
    )
    rc = "\n".join([
        "if [[ -f ~/.bashrc ]]; then source ~/.bashrc; fi",
        "set -o history", "shopt -s cmdhist lithist",
        "HISTCONTROL=", "HISTIGNORE=", "HISTTIMEFORMAT=",
        "__qcentral_emit() { builtin history 1 | python3 -c " + shlex.quote(helper) + "; }",
        "PS0='$(__qcentral_emit)'", "readonly PS0", "readonly -f __qcentral_emit", ""
    ])
    launcher = (
        "import os,base64;"
        "fd=os.memfd_create('qcentral-audit',0);"
        "os.set_inheritable(fd,True);"
        "os.write(fd,base64.b64decode(" + repr(base64.b64encode(rc.encode()).decode()) + "));"
        "os.execv('/bin/bash',['bash','--rcfile','/proc/self/fd/'+str(fd),'-i'])"
    )
    return "python3 -c " + shlex.quote(launcher)


class CommandMarkers:
    def __init__(self, nonce):
        self.prefix = ("\x1b]777;QCAUDIT;" + nonce + ";").encode()
        self.pending = b""

    def feed(self, chunk, final=False):
        self.pending += chunk
        events = []
        while self.pending:
            start = self.pending.find(self.prefix)
            if start < 0:
                keep = 0
                if not final:
                    for length in range(1, min(len(self.prefix), len(self.pending) + 1)):
                        if self.pending.endswith(self.prefix[:length]):
                            keep = length
                data = self.pending[:-keep] if keep else self.pending
                if data:
                    events.append(("o",data))
                self.pending = self.pending[-keep:] if keep else b""
                break
            if start:
                events.append(("o",self.pending[:start]))
                self.pending = self.pending[start:]
            end = self.pending.find(b"\x07",len(self.prefix))
            if end < 0:
                if final or len(self.pending) > 262144:
                    events.append(("o",self.pending))
                    self.pending = b""
                break
            packet, self.pending = self.pending[:end+1], self.pending[end+1:]
            try:
                value = json.loads(base64.b64decode(packet[len(self.prefix):-1],validate=True))
                if (not isinstance(value,dict) or not isinstance(value.get("command"),str)
                        or not isinstance(value.get("cwd"),str)):
                    raise ValueError("Invalid command marker")
                events.append(("c",value))
            except (ValueError,UnicodeError):
                events.append(("o",packet))
        return events
