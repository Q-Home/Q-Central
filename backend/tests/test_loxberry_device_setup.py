"""Verify the standalone installer without changing real system accounts."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from qcentral import loxberry_device_setup as setup


class SetupTests(unittest.TestCase):
    def credentials(self):
        return {"username":"loxberry","password":"X"*43}

    def test_prepare_skips_non_loxberry_without_requesting_a_password(self):
        client=Mock()
        with patch.object(setup,"is_loxberry",return_value=False):
            self.assertEqual(setup.prepare(client,{}),"skipped")
        client.post.assert_not_called()

    def test_password_never_enters_argv_and_ack_follows_verified_install(self):
        calls=[]
        client=Mock()
        desired=Mock();desired.json.return_value={"status":"pending","revision":"R"*32,"credentials":self.credentials()}
        completed=Mock();completed.json.return_value={"status":"applied"}
        client.post.side_effect=[desired,completed]
        with patch.object(setup,"install_password",side_effect=lambda value:calls.append(value)):
            self.assertEqual(setup.apply(client,{"central_url":"https://central.test","serial":"QBX-one"},"token"),"applied")
        self.assertEqual(calls,[self.credentials()])
        self.assertNotIn("credentials",client.post.call_args_list[1].kwargs["json"])
        self.assertEqual(client.post.call_args_list[1].kwargs["headers"],{"X-Agent-Token":"token"})

    def test_install_failure_never_acknowledges_and_applied_is_never_reinstalled(self):
        client=Mock()
        response=Mock();response.json.return_value={"status":"pending","revision":"R"*32,"credentials":self.credentials()}
        client.post.return_value=response
        with patch.object(setup,"install_password",side_effect=RuntimeError("write failed")):
            with self.assertRaises(RuntimeError):setup.apply(client,{"central_url":"https://central.test","serial":"QBX-one"},"token")
        self.assertEqual(client.post.call_count,1)
        client.reset_mock()
        response.json.return_value={"status":"applied","revision":"R"*32}
        with patch.object(setup,"install_password") as install:
            self.assertEqual(setup.apply(client,{"central_url":"https://central.test","serial":"QBX-one"},"token"),"applied")
            install.assert_not_called()

    def test_payload_cannot_inject_commands_or_choose_system_user(self):
        for value in ({"username":"root","password":"X"*43},{"username":"loxberry","password":"bad\nvalue"},
                      {"username":"loxberry","password":"short"},None):
            with self.assertRaises(ValueError):setup.validate_credentials(value)
        with self.assertRaises(ValueError):
            setup.post(Mock(),{"central_url":"http://central.test"},"/api/anything",{})

    @unittest.skipUnless(os.name=="posix" and shutil.which("htpasswd"),"Requires Linux apache2-utils")
    def test_real_bcrypt_update_preserves_other_users_metadata_and_can_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            password_file=Path(directory)/"htusers.dat"
            subprocess.run(["htpasswd","-c","-i","-B","-C","4",str(password_file),"other"],
                input="other-password\n",text=True,capture_output=True,check=True)
            os.chmod(password_file,0o640)
            before=password_file.stat()
            calls=[]
            original=setup.checked
            def checked(arguments,data):
                calls.append((arguments,data))
                if arguments[0]=="/usr/sbin/chpasswd":return
                return original(arguments,data)
            with patch.object(setup,"PASSWORD_FILE",password_file),patch.object(setup,"checked",side_effect=checked):
                setup.install_password(self.credentials())
                setup.install_password(self.credentials())
            self.assertEqual(password_file.stat().st_mode & 0o777,0o640)
            self.assertEqual((password_file.stat().st_uid,password_file.stat().st_gid),(before.st_uid,before.st_gid))
            self.assertIn("other:",password_file.read_text())
            self.assertIn("loxberry:$2",password_file.read_text())
            self.assertNotIn("X"*43,password_file.read_text())
            self.assertTrue(all("X"*43 not in " ".join(args) for args,_ in calls))
            self.assertEqual([data for args,data in calls if args[0]=="/usr/sbin/chpasswd"],["loxberry:"+("X"*43)+"\n"]*2)
            subprocess.run(["htpasswd","-v","-i",str(password_file),"loxberry"],
                input=("X"*43)+"\n",text=True,capture_output=True,check=True)
            subprocess.run(["htpasswd","-v","-i",str(password_file),"other"],
                input="other-password\n",text=True,capture_output=True,check=True)
            self.assertFalse(list(Path(directory).glob(".qbox-credentials-*")))

    @unittest.skipUnless(os.name=="posix" and shutil.which("htpasswd"),"Requires Linux apache2-utils")
    def test_staged_failure_keeps_original_password_file(self):
        with tempfile.TemporaryDirectory() as directory:
            password_file=Path(directory)/"htusers.dat"
            password_file.write_text("other:original-hash\n")
            original=password_file.read_bytes()
            def checked(arguments,data):
                if arguments[0]!="/usr/sbin/chpasswd":raise RuntimeError("hash write failed")
            with patch.object(setup,"PASSWORD_FILE",password_file),patch.object(setup,"checked",side_effect=checked):
                with self.assertRaises(RuntimeError):setup.install_password(self.credentials())
            self.assertEqual(password_file.read_bytes(),original)
            self.assertFalse(list(Path(directory).glob(".qbox-credentials-*")))
