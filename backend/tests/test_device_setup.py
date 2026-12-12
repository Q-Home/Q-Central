"""Hardware-free tests: all hostname and EEPROM mutations are mocked."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'qcentral' / 'device_setup.py'
spec = importlib.util.spec_from_file_location('device_setup', SOURCE)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class DeviceSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def interface(self, name, mac, physical=True, wireless=False, assigned='0'):
        path = self.root / name
        path.mkdir()
        if physical:
            (path / 'device').mkdir()
        if wireless:
            (path / 'wireless').mkdir()
        (path / 'address').write_text(mac)
        (path / 'type').write_text('1')
        (path / 'addr_assign_type').write_text(assigned)

    def test_prefers_builtin_ethernet_to_wifi_usb_and_virtual(self):
        self.interface('wlan0', '2c:cf:67:11:22:33', wireless=True)
        self.interface('zt123', '02:00:00:00:00:01', physical=False)
        self.interface('enx123', '00:11:22:33:44:55')
        self.interface('eth0', '2c:cf:67:12:34:56')
        self.assertEqual(setup.hardware_hostname(self.root), 'QBX-2CCF67123456')

    def test_physical_ethernet_with_predictable_name(self):
        self.interface('end0', '2c:cf:67:12:34:56')
        self.assertEqual(setup.hardware_hostname(self.root), 'QBX-2CCF67123456')

    def test_rejects_missing_invalid_and_changed_macs(self):
        for mac, assigned in [('00:00:00:00:00:00', '0'), ('garbage', '0'),
                              ('ff:ff:ff:ff:ff:ff', '0'), ('02:00:00:00:00:01', '3')]:
            with self.subTest(mac=mac):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    with patch.object(self, 'root', root):
                        self.interface('eth0', mac, assigned=assigned)
                    with self.assertRaises(RuntimeError):
                        setup.hardware_hostname(root)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                setup.hardware_hostname(Path(directory))

    def test_power_merge_preserves_nvme_and_other_settings(self):
        current = 'BOOT_ORDER=0xf416\nPCIE_PROBE=1\nWAIT_FOR_POWER_BUTTON=1\nPOWER_OFF_ON_HALT=0\n'
        updated = setup.power_config(current)
        self.assertIn('BOOT_ORDER=0xf416\nPCIE_PROBE=1\n', updated)
        self.assertIn('WAIT_FOR_POWER_BUTTON=0\n', updated)
        self.assertIn('POWER_OFF_ON_HALT=1\n', updated)
        self.assertEqual(setup.power_config(updated), updated)
        self.assertIn('WAIT_FOR_POWER_BUTTON=0\n', setup.power_config('BOOT_ORDER=0xf461\n'))

    def test_pi5_detection_and_nanopi_exclusion(self):
        model = self.root / 'model'
        for value, expected in [('Raspberry Pi 5 Model B Rev 1.0\0', True),
                                ('Raspberry Pi 4 Model B Rev 1.4\0', False), ('FriendlyElec NanoPi R5C\0', False)]:
            model.write_text(value)
            self.assertEqual(setup.is_pi5((model,)), expected)
        self.assertFalse(setup.is_pi5((self.root / 'missing',)))

    @patch.object(setup.subprocess, 'run')
    def test_non_pi5_never_calls_eeprom(self, run):
        with patch.object(setup, 'is_pi5', return_value=False):
            setup.configure_power()
        run.assert_not_called()

    @patch.object(setup.subprocess, 'run')
    def test_pi5_stages_update_without_reboot(self, run):
        staged = []
        def result(args, **kwargs):
            if args == ['rpi-eeprom-config']:
                return subprocess.CompletedProcess(args, 0, stdout='BOOT_ORDER=0xf416\n')
            if '--apply' in args:
                staged.append(Path(args[-1]).read_text())
            return subprocess.CompletedProcess(args, 0)
        run.side_effect = result
        with patch.object(setup, 'is_pi5', return_value=True):
            setup.configure_power()
        self.assertEqual(len(staged), 1)
        self.assertIn('WAIT_FOR_POWER_BUTTON=0\nPOWER_OFF_ON_HALT=1\n', staged[0])
        self.assertFalse(any('reboot' in call.args[0] for call in run.call_args_list))

    @patch.object(setup.subprocess, 'run')
    def test_already_configured_does_not_write_eeprom(self, run):
        run.return_value.stdout = 'WAIT_FOR_POWER_BUTTON=0\nPOWER_OFF_ON_HALT=1\nBOOT_ORDER=0xf416\n'
        with patch.object(setup, 'is_pi5', return_value=True):
            setup.configure_power()
        self.assertFalse(any('--apply' in call.args[0] for call in run.call_args_list))

    @patch.object(setup.subprocess, 'run')
    def test_dietpi_uses_native_hostname_helper(self, run):
        helper = self.root / 'change_hostname'
        helper.touch()
        setup.set_hostname('QBX-2CCF67123456', dietpi_helper=helper)
        run.assert_called_once_with(['bash', str(helper), 'QBX-2CCF67123456'], check=True)

    @patch.object(setup.subprocess, 'run')
    def test_generic_linux_updates_hostname_and_hosts(self, run):
        (self.root / 'hosts').write_text('127.0.0.1 localhost\n127.0.1.1 old-name alias\n::1 localhost\n')
        setup.set_hostname('QBX-2CCF67123456', etc=self.root, dietpi_helper=self.root / 'missing')
        self.assertEqual((self.root / 'hostname').read_text(), 'QBX-2CCF67123456\n')
        self.assertIn('127.0.1.1 QBX-2CCF67123456 alias\n', (self.root / 'hosts').read_text())
        self.assertIn('::1 localhost\n', (self.root / 'hosts').read_text())

    @patch.object(setup, 'configure_power')
    @patch.object(setup, 'set_hostname')
    @patch.object(setup, 'hardware_hostname', side_effect=RuntimeError('missing MAC'))
    def test_missing_mac_aborts_before_mutations(self, mac, hostname, power):
        with self.assertRaises(RuntimeError):
            setup.main()
        hostname.assert_not_called()
        power.assert_not_called()


if __name__ == '__main__':
    unittest.main()
