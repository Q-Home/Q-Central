import base64
import json
import os
import select
import tempfile
import time
import unittest

from qcentral.audit_shell import CommandMarkers,shell_command


class MarkerTests(unittest.TestCase):
    def test_every_packet_split_preserves_output_and_extracts_command(self):
        nonce="a"*24
        payload={"command":"echo €","cwd":"/root"}
        packet=b"\x1b]777;QCAUDIT;"+nonce.encode()+b";"+base64.b64encode(json.dumps(payload).encode())+b"\x07"
        raw=b"before"+packet+b"after"
        for split in range(len(raw)+1):
            parser=CommandMarkers(nonce)
            events=parser.feed(raw[:split])+parser.feed(raw[split:],final=True)
            self.assertEqual(b"".join(value for kind,value in events if kind=="o"),b"beforeafter")
            self.assertEqual([value for kind,value in events if kind=="c"],[payload])

    def test_prompt_is_not_delayed_and_other_control_sequences_are_preserved(self):
        parser=CommandMarkers("a"*24)
        self.assertEqual(parser.feed(b"root# "),[("o",b"root# ")])
        raw=b"\x1b[31mred\x1b[0m\x1b]52;clipboard\x07"
        self.assertEqual(b"".join(value for kind,value in parser.feed(raw,final=True) if kind=="o"),raw)

    def test_invalid_marker_and_partial_tail_remain_raw_output(self):
        parser=CommandMarkers("a"*24)
        raw=b"\x1b]777;QCAUDIT;"+b"a"*24+b";not-base64\x07tail"
        self.assertEqual(b"".join(value for kind,value in parser.feed(raw,final=True) if kind=="o"),raw)
        with self.assertRaises(ValueError):shell_command("invalid;nonce")


@unittest.skipUnless(os.name=="posix","Interactive Bash PTY test requires Linux")
class BashCommandTests(unittest.TestCase):
    def test_actual_bash_commands_include_edits_history_and_multiline_input(self):
        import pty
        nonce="audit_nonce_for_actual_bash_test"
        parser=CommandMarkers(nonce)
        commands=[]
        with tempfile.TemporaryDirectory() as home:
            pid,master=pty.fork()
            if pid==0:
                os.environ["HOME"]=home;os.environ["TERM"]="xterm";os.chdir(home)
                os.execv("/bin/sh",["sh","-c",shell_command(nonce)])
            os.set_blocking(master,False)
            def receive(count):
                deadline=time.monotonic()+10
                while time.monotonic()<deadline and len(commands)<count:
                    if select.select([master],[],[],0.1)[0]:
                        try:data=os.read(master,65536)
                        except OSError:break
                        for kind,value in parser.feed(data):
                            if kind=="c":commands.append(value["command"])
                self.assertGreaterEqual(len(commands),count)
            try:
                time.sleep(0.2)
                os.write(master,b"echo first\r");receive(1)
                os.write(master,b"echo old\x7f\x7f\x7fnew\r");receive(2)
                os.write(master,b"\x1b[A\r");receive(3)
                os.write(master,b"for n in 1 2; do\r echo $n\rdone\r");receive(4)
                self.assertEqual(commands[:3],["echo first","echo new","echo new"])
                self.assertIn("for n in 1 2",commands[3])
                self.assertIn("echo $n",commands[3])
                os.write(master,b"exit\r")
            finally:
                os.close(master)
                with __import__("contextlib").suppress(ProcessLookupError):os.kill(pid,15)
                os.waitpid(pid,0)
