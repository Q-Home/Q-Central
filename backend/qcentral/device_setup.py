"""Standalone device setup, embedded in the enrollment installer (stdlib only)."""
import re
import subprocess
import tempfile
from pathlib import Path


def hardware_hostname(net_root=Path('/sys/class/net')):
    # Prefer the built-in Ethernet port; never use WiFi, ZeroTier or a bridge.
    for interface in sorted(net_root.iterdir(), key=lambda p: (p.name != 'eth0', p.name)):
        if not (interface / 'device').exists() or (interface / 'wireless').exists():
            continue
        try:
            if (interface / 'type').read_text().strip() != '1':
                continue
            if (interface / 'addr_assign_type').read_text().strip() != '0':
                continue
            mac = (interface / 'address').read_text().strip().replace(':', '').upper()
        except OSError:
            continue
        if re.fullmatch(r'[0-9A-F]{12}', mac) and int(mac, 16) and not int(mac[:2], 16) & 1:
            return f'QBX-{mac}'
    raise RuntimeError('No permanent physical Ethernet MAC found; provisioning stopped')


def set_hostname(name, etc=Path('/etc'), dietpi_helper=Path('/boot/dietpi/func/change_hostname')):
    if dietpi_helper.is_file():
        subprocess.run(['bash', str(dietpi_helper), name], check=True)
    else:
        subprocess.run(['hostname', name], check=True)
        (etc / 'hostname').write_text(name + '\n')
        hosts_path = etc / 'hosts'
        hosts = hosts_path.read_text()
        if re.search(r'^127\.0\.1\.1\s', hosts, re.MULTILINE):
            hosts = re.sub(r'^(127\.0\.1\.1\s+)\S+', lambda m: m[1] + name, hosts, flags=re.MULTILINE)
        else:
            hosts = hosts.rstrip('\n') + f'\n127.0.1.1 {name}\n'
        hosts_path.write_text(hosts)
    print(f'Q-Box hostname: {name}', flush=True)


def is_pi5(model_paths=(Path('/proc/device-tree/model'), Path('/sys/firmware/devicetree/base/model'))):
    for path in model_paths:
        try:
            return path.read_text().rstrip('\x00').startswith('Raspberry Pi 5 Model ')
        except OSError:
            continue
    return False


def power_config(current):
    # Preserve BOOT_ORDER, PCIE_PROBE and every unrelated EEPROM setting.
    for key, value in (('WAIT_FOR_POWER_BUTTON', '0'), ('POWER_OFF_ON_HALT', '1')):
        pattern = rf'^{key}=.*$'
        if re.search(pattern, current, re.MULTILINE):
            current = re.sub(pattern, f'{key}={value}', current, flags=re.MULTILINE)
        else:
            current = current.rstrip('\n') + f'\n{key}={value}\n'
    return current


def configure_power():
    if not is_pi5():
        print('Non-Pi-5 device: EEPROM power settings skipped', flush=True)
        return
    subprocess.run(['apt-get', 'install', '-y', 'rpi-eeprom'], check=True)
    current = subprocess.run(['rpi-eeprom-config'], check=True, capture_output=True, text=True).stdout
    updated = power_config(current)
    if updated == current:
        print('Pi 5 power settings already configured', flush=True)
        return
    # Close before invoking the tool, also allowing tests on Windows.
    with tempfile.TemporaryDirectory(prefix='qbx-eeprom-') as directory:
        config = Path(directory) / 'boot.conf'
        config.write_text(updated)
        subprocess.run(['rpi-eeprom-config', '--apply', str(config)], check=True)
    print('Pi 5: EEPROM update scheduled. Reboot after provisioning to apply. '
          'Automatic boot on restored power enabled; no automatic reboot performed.', flush=True)


def main():
    name = hardware_hostname()
    set_hostname(name)
    configure_power()


if __name__ == '__main__':
    main()
