#!/usr/bin/env python3
"""Copy tracked working-tree files to a Pi, asking before each overwrite.

Uses OpenSSH's normal authentication (SSH keys or agent first, then OpenSSH's own
password prompt) and a private multiplexed connection, so any password never enters
Python, command arguments, environment variables or files. Key-only Pis work.
This transfers source only; dependency installation and activation are separate.
"""
import argparse
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

# Runs with a terminal on the Pi, after SCP has finished uploading the payload.
INSTALLER = r'''
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile

source = Path(sys.argv[1]) / 'payload'
destination = Path(sys.argv[2])

def reject_links(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise RuntimeError('Refusing remote symlink: ' + str(part))

def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()

copied = skipped = unchanged = 0
reject_links(destination)
destination.mkdir(parents=True, exist_ok=True)
for incoming in sorted(source.rglob('*')):
    if incoming.is_symlink():
        raise RuntimeError('Refusing uploaded symlink: ' + str(incoming))
    if incoming.is_dir():
        continue
    relative = incoming.relative_to(source)
    target = destination / relative
    reject_links(target)
    if target.exists():
        if not target.is_file():
            raise RuntimeError('Destination is not a regular file: ' + str(target))
        if digest(incoming) == digest(target) and (incoming.stat().st_mode & 0o777) == (target.stat().st_mode & 0o777):
            unchanged += 1
            continue
        answer = input('Overwrite ' + str(target) + '? [y/N] ').strip().lower()
        if answer not in ('y', 'yes'):
            print('Skipped ' + str(relative))
            skipped += 1
            continue
    target.parent.mkdir(parents=True, exist_ok=True)
    # Replace each complete file atomically; an interrupted copy cannot truncate
    # the application's existing file. Deployment as a whole is not atomic.
    descriptor, temporary = tempfile.mkstemp(prefix='.piframe-copy-', dir=target.parent)
    os.close(descriptor)
    try:
        shutil.copy2(incoming, temporary)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print('Copied ' + str(relative))
    copied += 1
print(f'Transfer complete: {copied} copied, {unchanged} unchanged, {skipped} declined.')
print('Dependencies and service activation have not been changed.')
'''


def stage_files(root, payload):
    """Use Git's manifest, preserving local edits but excluding private state."""
    manifest = subprocess.check_output(
        ['git', 'ls-files', '--cached', '-z'], cwd=root)
    count = 0
    for name in sorted(set(os.fsdecode(manifest).split('\0')) - {''}):
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts:
            raise RuntimeError(f'Unsafe tracked path: {name!r}')
        # Development-agent instructions are not application files. In this
        # checkout AGENTS.md points outside the repository to shared guidance.
        if relative.name in ('AGENTS.md', 'CLAUDE.md'):
            continue
        source = root / name
        if any(part.is_symlink() for part in (source, *source.parents)):
            raise RuntimeError(f'Refusing local symlink: {name}')
        if not source.exists():  # A tracked file deleted in the working tree.
            continue
        if not source.is_file():
            raise RuntimeError(f'Tracked path is not a regular file: {name}')
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        count += 1
    if not count:
        raise RuntimeError('No tracked files to deploy')
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='192.168.88.241', help='Pi IP address or hostname')
    parser.add_argument('--user', default='pi', help='SSH username (default: pi)')
    parser.add_argument('--port', type=int, default=22, help='SSH port (default: 22)')
    parser.add_argument('--destination', default='/home/pi/piframe', help='Absolute remote directory')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', args.host):
        parser.error('--host must be an IPv4 address or hostname')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', args.user):
        parser.error('Invalid SSH username')
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    destination = PurePosixPath(args.destination)
    if not destination.is_absolute() or destination == PurePosixPath('/') or '..' in destination.parts:
        parser.error('--destination must be an absolute directory other than /, without ..')
    for command in ('git', 'ssh', 'scp'):
        if not shutil.which(command):
            parser.error(f'Required command not found: {command}')
    if not sys.stdin.isatty():
        parser.error('Run from a terminal for password and overwrite prompts')

    with tempfile.TemporaryDirectory(prefix='piframe-scp-') as temporary:
        local = Path(temporary)
        payload = local / 'payload'
        count = stage_files(ROOT, payload)
        installer = local / 'install.py'
        installer.write_text(INSTALLER)
        socket = str(local / 'ssh')
        remote = f'{args.user}@{args.host}'
        options = ['-o', f'ControlPath={socket}', '-o', 'ConnectTimeout=15']
        ssh = ['ssh', *options, '-p', str(args.port)]
        staging = None
        connected = False
        print(f'Copying {count} tracked files to {remote}:{destination}', flush=True)
        print('SSH uses your key or agent; enter a password only if SSH prompts.', flush=True)
        try:
            # No authentication overrides: forcing password-only auth made the
            # script unusable against key-only hosts such as the frame's Pi.
            subprocess.run([*ssh, '-M', '-N', '-f', '-o', 'ControlPersist=no',
                            remote], check=True)
            connected = True

            def execute(*command, **kwargs):
                return subprocess.run([*ssh, '-o', 'BatchMode=yes', remote,
                                       shlex.join(command)], check=True, **kwargs)

            staging = execute('mktemp', '-d', '/tmp/piframe-upload.XXXXXXXX',
                              capture_output=True, text=True).stdout.strip()
            if not re.fullmatch(r'/tmp/piframe-upload\.[A-Za-z0-9]+', staging):
                raise RuntimeError('Unexpected remote staging path')
            subprocess.run(['scp', *options, '-o', 'BatchMode=yes', '-P', str(args.port),
                            '-p', '-r', str(payload), str(installer),
                            f'{remote}:{staging}/'], check=True)
            subprocess.run([*ssh, '-t', '-o', 'BatchMode=yes', remote,
                            shlex.join(['python3', staging + '/install.py',
                                        staging, str(destination)])], check=True)
        finally:
            if connected:
                if staging and re.fullmatch(r'/tmp/piframe-upload\.[A-Za-z0-9]+', staging):
                    cleanup = 'import shutil,sys; shutil.rmtree(sys.argv[1])'
                    result = subprocess.run([*ssh, '-o', 'BatchMode=yes', remote,
                                             shlex.join(['python3', '-c', cleanup, staging])])
                    if result.returncode:
                        print(f'WARNING: remove remote staging directory {staging}', file=sys.stderr)
                subprocess.run([*ssh, '-O', 'exit', remote], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, KeyboardInterrupt) as error:
        print(f'Deployment stopped: {error}', file=sys.stderr)
        sys.exit(1)
