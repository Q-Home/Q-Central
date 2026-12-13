"""Exercise provisioning decisions without touching a real Apache installation."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'qcentral' / 'device_setup.py'
spec = importlib.util.spec_from_file_location('https_device_setup', SOURCE)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class LoxBerryHTTPSTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for relative in ('config/system/general.json', 'libs/perllib/LoxBerry/System.pm',
                         'system/apache2/sites-available/001-default-ssl.conf',
                         'data/system/LoxBerryCA/certs/wwwcert.pem',
                         'data/system/LoxBerryCA/private/wwwkeywp.pem',
                         'data/system/LoxBerryCA/cacert.pem'):
            path = self.home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
        (self.home / 'webfrontend/htmlauth').mkdir(parents=True)
        self.sites = self.home / 'system/apache2/sites-enabled'
        self.sites.mkdir(parents=True)
        self.available = self.home / 'system/apache2/sites-available/001-default-ssl.conf'
        self.available.write_text('<VirtualHost *:443>\nSSLEngine On\n</VirtualHost>\n')
        self.enabled = self.sites / self.available.name
        self.http = self.sites / '000-default.conf'
        self.http.write_text('existing HTTP config')

    def test_requires_all_loxberry_markers(self):
        self.assertTrue(setup.is_loxberry(self.home))
        for relative in ('config/system/general.json', 'libs/perllib/LoxBerry/System.pm',
                         'webfrontend/htmlauth'):
            path = self.home / relative
            renamed = path.with_name(path.name + '.hidden')
            path.rename(renamed)
            with self.subTest(marker=relative), patch.object(setup.subprocess, 'run') as run:
                setup.configure_loxberry_https(self.home)
                run.assert_not_called()
                self.assertFalse(self.enabled.exists())
            renamed.rename(path)

    @patch.object(setup.subprocess, 'run')
    def test_activation_and_repeat_preserve_http_and_custom_port(self, run):
        self.available.write_text('<VirtualHost *:8443>\nSSLEngine On\n</VirtualHost>\n')
        setup.configure_loxberry_https(self.home)
        self.assertEqual(self.enabled.resolve(), self.available.resolve())
        self.assertEqual(self.http.read_text(), 'existing HTTP config')
        self.assertEqual(run.call_args_list[-1].args[0][-1], 'https://127.0.0.1:8443/')
        run.reset_mock()
        setup.configure_loxberry_https(self.home)
        self.assertFalse(any(c.args[0][:2] == ['systemctl', 'reload'] for c in run.call_args_list))

    @patch.object(setup.subprocess, 'run')
    def test_missing_certificate_helpers_do_not_change_apache(self, run):
        (self.home / 'data/system/LoxBerryCA/private/wwwkeywp.pem').unlink()
        with self.assertRaises(RuntimeError):
            setup.configure_loxberry_https(self.home)
        self.assertFalse(self.enabled.exists())
        run.assert_not_called()

    @patch.object(setup.subprocess, 'run')
    def test_conflicting_site_is_not_overwritten(self, run):
        self.enabled.write_text('custom site')
        with self.assertRaises(RuntimeError):
            setup.configure_loxberry_https(self.home)
        self.assertEqual(self.enabled.read_text(), 'custom site')
        run.assert_not_called()

    @patch.object(setup.subprocess, 'run')
    def test_initial_invalid_apache_is_left_untouched(self, run):
        run.side_effect = subprocess.CalledProcessError(1, ['apache2ctl'])
        with self.assertRaises(subprocess.CalledProcessError):
            setup.configure_loxberry_https(self.home)
        self.assertFalse(self.enabled.exists())
        self.assertEqual(run.call_count, 1)

    def test_failed_config_reload_or_probe_rolls_back_only_new_site(self):
        for failure_index in (2, 3, 4):
            calls = []
            def result(args, **kwargs):
                calls.append(args)
                if len(calls) == failure_index:
                    raise subprocess.CalledProcessError(1, args)
                return subprocess.CompletedProcess(args, 0)
            with self.subTest(failure_index=failure_index):
                with patch.object(setup.subprocess, 'run', side_effect=result):
                    with self.assertRaises(subprocess.CalledProcessError):
                        setup.configure_loxberry_https(self.home)
                self.assertFalse(self.enabled.exists())
                self.assertEqual(self.http.read_text(), 'existing HTTP config')
                self.assertEqual(calls[-1], ['systemctl', 'reload', 'apache2'])

    @patch.object(setup.subprocess, 'run')
    def test_failed_probe_preserves_preexisting_ssl_site(self, run):
        self.enabled.symlink_to('../sites-available/' + self.available.name)
        def result(args, **kwargs):
            if args[0] == 'curl':
                raise subprocess.CalledProcessError(35, args)
            return subprocess.CompletedProcess(args, 0)
        run.side_effect = result
        with self.assertRaises(subprocess.CalledProcessError):
            setup.configure_loxberry_https(self.home)
        self.assertTrue(self.enabled.is_symlink())
        self.assertFalse(any(c.args[0][0] == 'systemctl' for c in run.call_args_list))

    @patch.object(setup, 'configure_loxberry_https')
    @patch.object(setup, 'configure_power')
    @patch.object(setup, 'set_hostname')
    @patch.object(setup, 'hardware_hostname', return_value='QBX-001122334455')
    def test_enrollment_setup_calls_https(self, hostname, set_hostname, power, https):
        setup.main()
        https.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
