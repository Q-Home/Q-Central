"""Enroll root public-key SSH access using the existing authenticated agent link."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

LAST_SYNC = 0
SSH_DIR = Path('/etc/qbox-agent/ssh')
SSH_PORT = 2222


def public_key(value):
    if not isinstance(value, str) or not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]+={0,2}', value.strip()):
        raise ValueError('Expected an Ed25519 SSH public key')
    value = value.strip()
    blob = base64.b64decode(value.split()[1], validate=True)
    if len(blob) != 51 or blob[:19] != b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20':
        raise ValueError('Invalid Ed25519 SSH key')
    return value


def server_config(directory):
    return '\n'.join([
        f'Port {SSH_PORT}', f'HostKey {directory}/host_ed25519',
        f'AuthorizedKeysFile {directory}/authorized_keys',
        'PidFile /run/qbox-central-sshd.pid', 'AllowUsers root',
        'PermitRootLogin prohibit-password', 'PubkeyAuthentication yes',
        'AuthenticationMethods publickey', 'PasswordAuthentication no',
        'KbdInteractiveAuthentication no', 'PermitEmptyPasswords no',
        'UsePAM yes', 'StrictModes yes', 'AllowTcpForwarding no',
        'AllowAgentForwarding no', 'X11Forwarding no', 'PermitTunnel no',
        'PermitUserEnvironment no', 'LoginGraceTime 20', 'MaxAuthTries 3',
        'MaxSessions 4', 'MaxStartups 5:30:10', 'LogLevel VERBOSE', ''])


def prepare():
    if os.geteuid() != 0:
        raise RuntimeError('SSH setup requires root')
    if not Path('/usr/sbin/sshd').exists() or not shutil.which('ssh-keygen'):
        environment = {**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'}
        subprocess.run(['apt-get', 'update'], check=True, timeout=120, env=environment)
        subprocess.run(['apt-get', 'install', '-y', 'openssh-server'], check=True, timeout=180, env=environment)
    SSH_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    host = SSH_DIR / 'host_ed25519'
    if not host.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(host)],
                       check=True, timeout=15)


def managed_setup(*arguments, timeout=90):
    subprocess.run(['systemd-run', '--quiet', '--wait', '--pipe', '--collect',
                    '--working-directory=/opt/qbox-agent', sys.executable,
                    '-m', 'qbox_agent.ssh_access', *arguments], check=True, timeout=timeout)


def configure(key):
    key = public_key(key)
    if os.geteuid() != 0:
        raise RuntimeError('SSH setup requires root')
    sshd = shutil.which('sshd') or '/usr/sbin/sshd'
    SSH_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    host = SSH_DIR / 'host_ed25519'
    if not host.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(host)],
                       check=True, timeout=15)
    (SSH_DIR / 'authorized_keys').write_text('restrict,pty ' + key + ' qcentral-managed\n')
    (SSH_DIR / 'authorized_keys').chmod(0o600)
    config = SSH_DIR / 'sshd_config'
    config.write_text(server_config(SSH_DIR))
    Path('/run/sshd').mkdir(mode=0o755, exist_ok=True)
    subprocess.run([sshd, '-t', '-f', str(config)], check=True, timeout=15)
    unit = Path('/etc/systemd/system/qbox-central-ssh.service')
    unit.write_text('\n'.join([
        '[Unit]', 'Description=Q-Central key-authenticated Q-Box SSH',
        'After=network.target', '[Service]', 'Type=simple',
        'RuntimeDirectory=sshd', 'RuntimeDirectoryMode=0755', 'RuntimeDirectoryPreserve=yes',
        f'ExecStart={sshd} -D -e -f {config}', 'Restart=on-failure',
        '[Install]', 'WantedBy=multi-user.target', '']))
    subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=30)
    subprocess.run(['systemctl', 'enable', '--now', 'qbox-central-ssh.service'], check=True, timeout=30)
    subprocess.run(['systemctl', 'restart', 'qbox-central-ssh.service'], check=True, timeout=30)


def sync_access(cfg, token):
    global LAST_SYNC
    if time.monotonic() - LAST_SYNC < 300:
        return
    LAST_SYNC = time.monotonic()
    if not cfg['central_url'].startswith('https://'):
        print('Q-Central SSH setup requires an HTTPS central URL', flush=True)
        return
    try:
        # Generate a dedicated host key before registering its public half.
        host = SSH_DIR / 'host_ed25519'
        SSH_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not host.exists():
            # Also handles OTA from an old updater that did not install OpenSSH.
            managed_setup('--prepare', timeout=330)
        host_key = public_key(' '.join(host.with_suffix('.pub').read_text().split()[:2]))
        url = cfg['central_url'].rstrip('/') + '/api/agent/ssh/bootstrap'
        body = {'serial': cfg['serial'], 'host_key': host_key, 'ready': False}
        headers = {'X-Agent-Token': token}
        response = requests.post(url, headers=headers, json=body, timeout=20)
        if response.status_code == 404:
            return  # Compatible with a Central that has not been updated yet.
        response.raise_for_status()
        key = public_key(response.json()['public_key'])
        state = Path('/etc/qbox-agent/ssh-access.json')
        expected = {'public_key': key, 'host_key': host_key}
        current = json.loads(state.read_text()) if state.exists() else {}
        installed = (SSH_DIR / 'authorized_keys').read_text() if (SSH_DIR / 'authorized_keys').exists() else ''
        active = subprocess.run(['systemctl', 'is-active', '--quiet', 'qbox-central-ssh.service'],
                                check=False, timeout=15).returncode == 0
        if current != expected or key not in installed or not active:
            # Like OTA updates, use the system manager to perform root setup
            # outside any filesystem restrictions on the long-running agent.
            managed_setup('--configure', key)
            state.write_text(json.dumps(expected))
            state.chmod(0o600)
        body['ready'] = True
        response = requests.post(url, headers=headers, json=body, timeout=20)
        response.raise_for_status()
    except Exception as exc:
        # SSH setup problems must not interrupt heartbeats or OTA recovery.
        print(f'Q-Central SSH setup unavailable: {type(exc).__name__}', flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--prepare']:
        prepare()
    elif len(sys.argv) == 3 and sys.argv[1] == '--configure':
        configure(sys.argv[2])
    else:
        raise SystemExit('Usage: python -m qbox_agent.ssh_access --prepare | --configure <public-key>')
