"""Compile the delivered script and verify hardware identity hand-off."""
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from qcentral import production_device_setup as setup


class ProductionInstallerTests(unittest.TestCase):
    def test_root_flow_uses_hardware_serial_in_registration_and_legacy_install(self):
        serial="QBX-001122334455"
        requests=[];commands=[]
        with tempfile.TemporaryDirectory() as directory:
            hardware=Path(directory)/"hardware.py"
            hardware.write_text("def hardware_hostname():\n    return '"+serial+"'\n")
            def transport(base,path,body=None):
                requests.append((path,body))
                if path.endswith("/enroll"):return json.dumps({"serial":body["serial"],"run_id":"run","claim_token":"private-claim"}).encode()
                if path.endswith("install.sh"):return b"#!/bin/bash\nexit 0\n"
                return json.dumps({"assignment_url":"https://central.test/assign?device="+serial}).encode()
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                result=setup.produce("https://central.test","private-ticket",hardware,transport,
                    lambda args,**kwargs:commands.append(args))
            self.assertEqual(result,serial)
            self.assertEqual(requests[0][1]["serial"],serial)
            self.assertEqual(commands[0][commands[0].index("--serial")+1],serial)
            self.assertEqual(requests[-1][1]["serial"],serial)
            self.assertNotIn("private-claim",output.getvalue())
            self.assertNotIn("private-ticket",output.getvalue())

    def test_server_identity_mismatch_never_runs_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            hardware=Path(directory)/"hardware.py"
            hardware.write_text("def hardware_hostname(): return 'QBX-001122334455'\n")
            calls=[]
            with self.assertRaises(ValueError):
                setup.produce("https://central.test","ticket",hardware,
                    lambda *args:json.dumps({"serial":"QBX-001122334466"}).encode(),lambda *args,**kw:calls.append(args))
            self.assertEqual(calls,[])

    def test_generated_factory_script_has_valid_bash_and_embedded_python(self):
        from qcentral.production import production_script
        script=production_script()
        for marker in ("QBOX_PRODUCTION_HARDWARE","QBOX_PRODUCTION_HELPER"):
            embedded=script.split("<<'"+marker+"'\n",1)[1].split("\n"+marker+"\n",1)[0]
            compile(embedded,marker,"exec")
        self.assertNotIn("--serial)",script)
        if shutil.which("bash"):
            subprocess.run(["bash","-n"],input=script,text=True,capture_output=True,check=True)
