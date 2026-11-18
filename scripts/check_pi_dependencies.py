#!/usr/bin/env python3
"""Check dependencies, accounting for reviewed piwheels ARMv6 aliases.

piwheels serves identical ARMv6/ARMv7 archives under both filenames. Their
internal WHEEL tags can still say ARMv7. Accept this metadata discrepancy only
for the exact URL, version and archive hash in our selected ARMv6 manifest.
Do not edit installed metadata or suppress other pip check failures.
"""
from email.parser import Parser
import importlib.metadata
import json
from pathlib import Path
import re
import subprocess
import sys


def reviewed_alias(name, version, artifacts, supported, distribution=importlib.metadata.distribution):
    from pip._vendor.packaging.tags import parse_tag

    normalized = re.sub(r'[-_.]+', '-', name).lower()
    artifact = artifacts.get(normalized)
    if not artifact or artifact['version'] != version:
        return False
    url = artifact['url']
    if not url.startswith('https://www.piwheels.org/simple/') or not url.endswith('-linux_armv6l.whl'):
        return False
    installed = distribution(name)
    if installed.version != version:
        return False
    origin = json.loads(installed.read_text('direct_url.json') or '{}')
    if (origin.get('url') != url or
            origin.get('archive_info', {}).get('hashes', {}).get('sha256') != artifact['sha256']):
        return False
    headers = Parser().parsestr(installed.read_text('WHEEL') or '')
    tags = set()
    for value in headers.get_all('Tag', []):
        tags.update(parse_tag(value))
    return bool(tags) and all(
        tag.platform == 'linux_armv7l' and
        f'{tag.interpreter}-{tag.abi}-linux_armv6l' in supported
        for tag in tags)


def check(manifest):
    from pip._vendor.packaging.tags import sys_tags

    result = subprocess.run([sys.executable, '-m', 'pip', 'check'],
                            capture_output=True, text=True)
    if not result.returncode:
        print(result.stdout, end='')
        return
    supported = {str(tag) for tag in sys_tags()}
    artifacts = json.loads(Path(manifest).read_text())['artifacts']
    lines = (result.stdout + result.stderr).strip().splitlines()
    if result.returncode != 1 or not lines:
        raise RuntimeError('pip check failed: ' + result.stdout + result.stderr)
    accepted = []
    for line in lines:
        match = re.fullmatch(r'(\S+) (\S+) is not supported on this platform', line)
        if not match or not reviewed_alias(*match.groups(), artifacts, supported):
            raise RuntimeError('pip check failed: ' + result.stdout + result.stderr)
        accepted.append(match.group(1))
    print('Dependency check passed; verified pinned piwheels ARMv6 aliases: ' + ', '.join(accepted))


if __name__ == '__main__':
    from deploy_pi import ROOT, check_target

    profile = check_target()
    check(ROOT / f'deployment/pi-{profile}-artifacts.json')
