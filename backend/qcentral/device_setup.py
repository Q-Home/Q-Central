"""Standalone device setup, embedded in the enrollment installer (stdlib only)."""
import os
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


def is_loxberry(home=Path('/opt/loxberry')):
    # Require independent LoxBerry installation markers, never just a hostname.
    return ((home / 'config/system/general.json').is_file()
            and (home / 'libs/perllib/LoxBerry/System.pm').is_file()
            and (home / 'webfrontend/htmlauth').is_dir())


def nonempty_file(path):
    return path.is_file() and path.stat().st_size > 0


def _create_loxberry_certificates(home):
    ca = home / 'data/system/LoxBerryCA'
    public = ca / 'certs/wwwcert.pem'
    key = ca / 'private/wwwkeywp.pem'
    authority = ca / 'cacert.pem'
    if all(nonempty_file(path) for path in (public, key, authority)):
        return
    if ca.is_symlink() or (ca.exists() and not ca.is_dir()):
        raise RuntimeError('LoxBerry CA path is not a regular directory; existing state preserved')
    if ca.resolve().parent != (home / 'data/system').resolve():
        raise RuntimeError('Unexpected LoxBerry CA location; existing state preserved')
    for path in (home / 'sbin/CA.pl', home / 'sbin/makewwwcert.sh', home / 'config/system/ca.cnf'):
        if not nonempty_file(path):
            raise RuntimeError(f'LoxBerry certificate helper/configuration missing: {path}')
    environment = dict(os.environ)
    environment['LBHOMEDIR'] = str(home)
    libraries = str(home / 'libs/perllib')
    environment['PERL5LIB'] = libraries + (os.pathsep + environment['PERL5LIB'] if environment.get('PERL5LIB') else '')
    fresh = not any(nonempty_file(path) for path in
                    (authority, ca / 'private/cakey.pem', ca / 'randb64'))
    if fresh:
        # CA.pl -newca recreates its directory. Invoke it only when no files or
        # symlinks exist there; never rotate or erase an existing/partial CA.
        if ca.exists() and any(path.is_file() or path.is_symlink() for path in ca.rglob('*')):
            raise RuntimeError('Incomplete LoxBerry CA contains existing files; preserved for operator recovery')
        ca.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(['perl', str(home / 'sbin/CA.pl'), '-newca'], check=True, timeout=180,
                           env=environment, stdin=subprocess.DEVNULL, capture_output=True, umask=0o077)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f'LoxBerry CA initialization failed (exit {exc.returncode}); inspect CA.pl') from None
        print('LoxBerry CA initialized', flush=True)
    for path in (authority, ca / 'private/cakey.pem', ca / 'randb64',
                 ca / 'index.txt', ca / 'serial'):
        if not path.is_file() or (path.name != 'index.txt' and not path.stat().st_size):
            raise RuntimeError(f'LoxBerry CA incomplete: {path}; existing CA preserved')
    # The vendor helper creates/signs a web certificate using the existing CA.
    # It may restart Apache itself; do not call checkcerts.sh, which can delete
    # and replace the entire CA automatically.
    try:
        subprocess.run(['bash', str(home / 'sbin/makewwwcert.sh')], check=True, timeout=240,
                       env=environment, stdin=subprocess.DEVNULL, capture_output=True, umask=0o077)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f'LoxBerry web certificate creation failed (exit {exc.returncode}); inspect makewwwcert.sh') from None
    if not all(nonempty_file(path) for path in (public, key, authority)):
        raise RuntimeError('LoxBerry helper did not produce the required HTTPS certificate/key')
    subprocess.run(['openssl', 'verify', '-CAfile', str(authority), str(public)],
                   check=True, timeout=20, capture_output=True)
    certificate_key = subprocess.run(['openssl', 'x509', '-in', str(public), '-pubkey', '-noout'],
                                    check=True, timeout=20, capture_output=True).stdout
    private_key = subprocess.run(['openssl', 'pkey', '-in', str(key), '-pubout'],
                                check=True, timeout=20, capture_output=True, stdin=subprocess.DEVNULL).stdout
    if not certificate_key or certificate_key != private_key:
        raise RuntimeError('LoxBerry HTTPS certificate does not match its private key')
    key.chmod(0o600)
    if fresh:
        ca.chmod(0o755)
        (ca / 'certs').chmod(0o755)
        (ca / 'private').chmod(0o700)
        (ca / 'randb64').chmod(0o600)
        (ca / 'private/cakey.pem').chmod(0o600)
    public.chmod(0o644)
    if fresh:
        authority.chmod(0o644)
    print('LoxBerry HTTPS certificate created and verified', flush=True)


def ensure_loxberry_certificates(home):
    ca = home / 'data/system/LoxBerryCA'
    if all(nonempty_file(ca / relative) for relative in
           ('certs/wwwcert.pem', 'private/wwwkeywp.pem', 'cacert.pem')):
        return
    # Serialize inspection and the native CA initializer, which recreates its
    # directory. The lock is outside that directory and contains no secrets.
    if os.name != 'posix':
        raise RuntimeError('LoxBerry certificate initialization requires Linux')
    import fcntl
    ca.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(ca.parent / '.qcentral-https.lock',
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _create_loxberry_certificates(home)


def configure_loxberry_https(home=Path('/opt/loxberry')):
    if not is_loxberry(home):
        print('Non-LoxBerry device: HTTPS setup skipped', flush=True)
        return
    apache = home / 'system/apache2'
    available = apache / 'sites-available/001-default-ssl.conf'
    enabled_dir = apache / 'sites-enabled'
    if not available.is_file() or not enabled_dir.is_dir():
        raise RuntimeError('LoxBerry HTTPS configuration missing; Apache unchanged')
    # Preserve the configured HTTPS port and all existing certificate settings.
    match = re.search(r'<VirtualHost\s+\*:(\d+)\s*>', available.read_text(), re.IGNORECASE)
    if not match or not 1 <= int(match[1]) <= 65535:
        raise RuntimeError('Cannot determine LoxBerry HTTPS port; Apache unchanged')
    port = match[1]
    enabled = enabled_dir / available.name
    already_enabled = any(path.resolve() == available.resolve() for path in enabled_dir.iterdir())
    if not already_enabled and (enabled.exists() or enabled.is_symlink()):
        raise RuntimeError(f'Conflicting Apache site: {enabled}; Apache unchanged')

    ensure_loxberry_certificates(home)

    # Check the current state before changing it.
    subprocess.run(['apache2ctl', 'configtest'], check=True, timeout=30)
    created = False
    try:
        if not already_enabled:
            enabled.symlink_to('../sites-available/' + available.name)
            created = True
            subprocess.run(['apache2ctl', 'configtest'], check=True, timeout=30)
            subprocess.run(['systemctl', 'reload', 'apache2'], check=True, timeout=30)
        # Accept self-signed LoxBerry TLS, but require an HTTP response over TLS.
        # Authentication responses are valid; no credentials are needed here.
        subprocess.run(['curl', '--insecure', '--silent', '--show-error',
                        '--output', '/dev/null', '--connect-timeout', '5',
                        '--max-time', '10', f'https://127.0.0.1:{port}/'],
                       check=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        if created:
            enabled.unlink()
            subprocess.run(['apache2ctl', 'configtest'], check=True, timeout=30)
            subprocess.run(['systemctl', 'reload', 'apache2'], check=True, timeout=30)
            print('LoxBerry HTTPS activation failed; previous Apache sites restored', flush=True)
        raise
    print(f'LoxBerry HTTPS verified on port {port}; HTTP configuration preserved', flush=True)


def main():
    name = hardware_hostname()
    set_hostname(name)
    configure_power()
    configure_loxberry_https()


if __name__ == '__main__':
    main()
