"""Initialize missing certificates, preserve CAs and verify actual OpenSSL output."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from qcentral import device_setup as setup


@unittest.skipUnless(os.name=="posix","Device certificate initialization requires Linux")
class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home=Path(self.temp.name)
        self.ca=self.home/"data/system/LoxBerryCA"
        (self.home/"sbin").mkdir()
        (self.home/"config/system").mkdir(parents=True)
        for relative in ("sbin/CA.pl","sbin/makewwwcert.sh","config/system/ca.cnf"):
            (self.home/relative).write_text("fixture")

    def ca_files(self):
        for relative,content in (("cacert.pem","authority"),("private/cakey.pem","ca-key"),
                                 ("randb64","password"),("index.txt",""),("serial","01")):
            path=self.ca/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(content)
        (self.ca/"newcerts").mkdir(exist_ok=True)

    def web_files(self):
        for relative in ("certs/wwwcert.pem","private/wwwkeywp.pem"):
            path=self.ca/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text("web-fixture")

    def fake_run(self,args,**kwargs):
        if args[0]=="perl":
            self.assertEqual(kwargs["env"]["LBHOMEDIR"],str(self.home))
            self.assertTrue(kwargs["env"]["PERL5LIB"].startswith(str(self.home/"libs/perllib")))
            self.assertEqual(kwargs["stdin"],subprocess.DEVNULL)
            self.ca_files()
        elif args[0]=="bash":
            self.web_files()
        return subprocess.CompletedProcess(args,0,stdout=b"matching-public-key",stderr=b"")

    def test_empty_install_initializes_ca_then_leaf_and_repeat_keeps_identity(self):
        with patch.object(setup.subprocess,"run",side_effect=self.fake_run) as run:
            setup.ensure_loxberry_certificates(self.home)
            commands=[call.args[0] for call in run.call_args_list]
            self.assertEqual(commands[0],["perl",str(self.home/"sbin/CA.pl"),"-newca"])
            self.assertEqual(commands[1],["bash",str(self.home/"sbin/makewwwcert.sh")])
            self.assertEqual((self.ca/"private/wwwkeywp.pem").stat().st_mode & 0o777,0o600)
            run.reset_mock()
            setup.ensure_loxberry_certificates(self.home)
            run.assert_not_called()

    def test_missing_leaf_reuses_ca_without_replacing_authority(self):
        self.ca_files()
        original=(self.ca/"cacert.pem").read_bytes()
        with patch.object(setup.subprocess,"run",side_effect=self.fake_run) as run:
            setup.ensure_loxberry_certificates(self.home)
            self.assertEqual(run.call_args_list[0].args[0][0],"bash")
            self.assertFalse(any(call.args[0][0]=="perl" for call in run.call_args_list))
        self.assertEqual((self.ca/"cacert.pem").read_bytes(),original)

    def test_partial_or_symlink_ca_is_preserved_instead_of_reinitialized(self):
        self.ca.mkdir(parents=True)
        saved=self.ca/"old-private.pem";saved.write_text("do-not-delete")
        with patch.object(setup.subprocess,"run") as run:
            with self.assertRaises(RuntimeError):setup.ensure_loxberry_certificates(self.home)
            run.assert_not_called()
        self.assertEqual(saved.read_text(),"do-not-delete")
        self.ca.rename(self.home/"preserved-ca")
        self.ca.symlink_to(self.home/"preserved-ca",target_is_directory=True)
        with patch.object(setup.subprocess,"run") as run:
            with self.assertRaises(RuntimeError):setup.ensure_loxberry_certificates(self.home)
            run.assert_not_called()

    def test_native_helper_failure_stops_and_does_not_enable_apache(self):
        with patch.object(setup.subprocess,"run",side_effect=subprocess.CalledProcessError(1,["perl"])):
            with self.assertRaisesRegex(RuntimeError,"initialization failed"):
                setup.ensure_loxberry_certificates(self.home)
        self.assertFalse((self.home/"system/apache2/sites-enabled/001-default-ssl.conf").exists())

    @unittest.skipUnless(shutil.which("openssl") and shutil.which("perl") and shutil.which("bash"),"OpenSSL/Perl/Bash required")
    def test_real_ca_leaf_chain_key_permissions_and_missing_leaf_recovery(self):
        # Fixture vendor entry points use real OpenSSL; no OS services or real
        # LoxBerry directories are touched by this integration test.
        (self.home/"sbin/CA.pl").write_text(r'''
use strict;
use warnings;
use File::Path qw(make_path);
my $ca="$ENV{LBHOMEDIR}/data/system/LoxBerryCA";
die "PERL5LIB missing" unless $ENV{PERL5LIB};
make_path("$ca/certs","$ca/private","$ca/newcerts");
system("openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","2",
       "-subj","/CN=Fixture CA","-keyout","$ca/private/cakey.pem","-out","$ca/cacert.pem")==0 or die "CA failed";
for my $pair (["index.txt",""],["serial","01\n"],["randb64","fixture-password\n"]) {
    open(my $file,">","$ca/$pair->[0]") or die "write failed";
    print $file $pair->[1];close($file);
}
''')
        (self.home/"sbin/makewwwcert.sh").write_text(r'''#!/bin/bash
set -eu
ca="$LBHOMEDIR/data/system/LoxBerryCA"
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=QBX-fixture" -keyout "$ca/private/wwwkeywp.pem" -out "$ca/newcerts/www.csr"
openssl x509 -req -in "$ca/newcerts/www.csr" -CA "$ca/cacert.pem" -CAkey "$ca/private/cakey.pem" -CAcreateserial -days 1 -out "$ca/certs/wwwcert.pem"
''')
        setup.ensure_loxberry_certificates(self.home)
        fingerprint=hashlib.sha256((self.ca/"cacert.pem").read_bytes()).hexdigest()
        self.assertEqual((self.ca/"private/wwwkeywp.pem").stat().st_mode & 0o777,0o600)
        self.assertEqual((self.ca/"randb64").stat().st_mode & 0o777,0o600)
        subprocess.run(["openssl","verify","-CAfile",str(self.ca/"cacert.pem"),str(self.ca/"certs/wwwcert.pem")],
                       check=True,capture_output=True)
        (self.ca/"certs/wwwcert.pem").unlink()
        (self.ca/"private/wwwkeywp.pem").unlink()
        setup.ensure_loxberry_certificates(self.home)
        self.assertEqual(hashlib.sha256((self.ca/"cacert.pem").read_bytes()).hexdigest(),fingerprint)
