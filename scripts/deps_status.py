#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 scullymi
"""Pinned dependencies against their newest upstream releases, and the HDL copied into fpga/
against its upstream repositories.

Read-only: asks GitHub over HTTPS (git ls-remote, the public API for the forks) and changes nothing
in the checkouts. For the copied HDL it clones each upstream repository without file contents into
a temporary folder and asks git log, which has no limit on commits or files. The workflow
upstream.yml runs --vendored --ci every Saturday. docs/dependencies.md says what to do with the
result.

Usage: scripts/deps_status.py [--vendored] [--ci]
  --vendored  only the copied HDL
  --ci        exit 1 when a copied file changed upstream since its review, or GitHub did not answer
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

## name, checkout path, upstream repository, our fork on GitHub or None, remark
DEPS = [
    ('pico-sdk', 'external/pico-sdk', 'raspberrypi/pico-sdk', None,
     'brings lwIP, mbedTLS, BTstack, cyw43'),
    ('TinyUSB', 'external/tinyusb', 'hathach/tinyusb', None,
     'a commit of master with tuh_hid_report_failed_cb(), until a release has it'),
    ('Pico-PIO-USB', 'external/Pico-PIO-USB', 'sekigon-gonnoc/Pico-PIO-USB', None,
     "the commit TinyUSB's tools/get_deps.py names"),
    ('FPGA-Companion', 'external/FPGA-Companion', 'MiSTle-Dev/FPGA-Companion',
     'scullymi/FPGA-Companion', "Till's upstream, merged into branch game20k"),
    ('rcheevos', 'external/FPGA-Companion/src/rcheevos', 'RetroAchievements/rcheevos', None,
     'changes the User-Agent sent to RetroAchievements'),
    ('Unity', 'external/unity', 'ThrowTheSwitch/Unity', None, 'tests only'),
]
## HDL copied into fpga/: name, upstream repository, commit the copy is taken from, newest
# upstream commit already looked at, local folder, the same folder upstream, files in the local
# folder that come from elsewhere, further upstream paths. Every file under the local folder
# except README.md and LICENSE is watched. A local file instead of a folder stands for the one
# upstream file it is derived from. After looking at a reported change, set the fourth
# field to the newest upstream commit of the report. Taking everything over moves the third,
# a single change taken over is named in the folder's README.
VENDORED = [
    ('Galaga', 'DECAfpga/Arcade_Galaga', 'e06ba91', 'e06ba91',
     'fpga/galaga_hdmi/src/rtl_dar', 'rtl_dar', (), ()),
    ('Pac-Man', 'MiSTer-devel/Arcade-Pacman_MiSTer', '6b5ccb0', '6b5ccb0',
     'fpga/pacman_hdmi/src/rtl_pacman', 'rtl',
     ('g20k_dpram.vhd', 'pacman_mirror.vhd', 'sn76489_top.vhd', 'ym2149.vhd'), ()),
    # one copy for 1942, 1943, Ghosts'n Goblins and Pang
    ('jtcores', 'jotego/jtcores', 'f81818b', 'f81818b',
     'fpga/vendor/jtcores', '', ('mc6809i_LICENSE.md',),
     ('modules/jt12', 'modules/jtopl', 'modules/jt6295',
      'modules/jtframe/hdl/cpu/t80/T80s.v')),   # T80s.v: fetched for the simulation
    ('mc6809 licence', 'cavnex/mc6809', '17e94a6', '17e94a6',
     'fpga/vendor/jtcores/modules/jtframe/hdl/cpu/mc6809i_LICENSE.md',
     'documentation/LICENSE.md', (), ()),
    # jt49: the submodule commit, the copy in fpga/vendor/jt49
    ('jt12', 'jotego/jt12', 'aad286d', 'aad286d', 'fpga/vendor/jt12/hdl', 'hdl', (),
     ('jt49',)),
    ('jt49', 'jotego/jt49', '947e2e1', '947e2e1', 'fpga/vendor/jt49/hdl', 'hdl', (), ()),
    ('jtopl', 'jotego/jtopl', 'da13e94', 'da13e94', 'fpga/vendor/jtopl/hdl', 'hdl', (), ()),
    ('jt6295', 'jotego/jt6295', 'f55e8e2', 'f55e8e2', 'fpga/vendor/jt6295/hdl', 'hdl', (), ()),
    # jteeprom lives in jtcores since jotego/jteeprom was archived
    ('jteeprom', 'jotego/jtcores', 'f81818b', 'f81818b', 'fpga/vendor/jteeprom/hdl',
     'modules/jteeprom/hdl', (), ()),
    ('Dig Dug', 'MiSTer-devel/Arcade-DigDug_MiSTer', '3022bcc', '3022bcc',
     'fpga/digdug_hdmi/src/rtl_digdug', 'rtl', (), ('LICENSE',)),
    # README.upstream.md is the repository's README.md. spram.v, dpram_dc.v and tp_lpf_sel.sv are
    # ours, standing in for upstream's two RAMs and its three filters
    ('Time Pilot', 'MiSTer-devel/Arcade-TimePilot_MiSTer', '5a148e2', '5a148e2',
     'fpga/timepilot_hdmi/src/rtl_timepilot', 'rtl',
     ('README.upstream.md', 'spram.v', 'dpram_dc.v', 'tp_lpf_sel.sv'),
     ('README.md', 'rtl/ram_rom/spram.vhd', 'rtl/ram_rom/dpram_dc.vhd',
      'rtl/sound/Filters/tp_lpf_light.v', 'rtl/sound/Filters/tp_lpf_medium.v',
      'rtl/sound/Filters/tp_lpf_heavy.v')),
    ('MiSTeryNano', 'MiSTle-Dev/MiSTeryNano', 'a39e4a3', 'a39e4a3', 'fpga/common/src/misc',
     'src/misc', ('sd_card.v', 'sd_rw.v', 'sdcmd_ctrl.v'),
     ('src/tang/nano20k/gowin_dpb/sector_dpram.v',)),
    # MiSTle-Dev/NanoMig#168 brought sd_card.v and sd_rw.v
    ('Nanomig', 'MiSTle-Dev/Nanomig', '645a907', '645a907', 'fpga/common/src/misc', 'src/misc',
     ('hid.v', 'mcu_spi.v', 'osd_u8g2.v', 'sysctrl.v'), ()),
    ('hdmi', 'hdl-util/hdmi', '08936f6', '517e214', 'fpga/common/src/hdmi', 'src', (), ()),
    ('NESTang', 'nand2mario/nestang', '1c00dc5', '5b24a71',
     'fpga/common/src/sdram_fb.v', 'src/sdram_nes.v', (), ()),
]
RELEASE = re.compile(r'^v?(\d+)\.(\d+)(?:\.(\d+))?$')


def git_run(*args):
    """A read-only git command, its exit code and output."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS='0')
    return subprocess.run(['git', *args], capture_output=True, text=True, env=env)


def git(*args):
    """Output of a read-only git command, '' when it fails."""
    r = git_run(*args)
    return r.stdout.strip() if r.returncode == 0 else ''


def version(tag):
    """(major, minor, patch) of a release tag, None for anything else."""
    m = RELEASE.match(tag)
    return tuple(int(x or 0) for x in m.groups()) if m else None


def latest_release(repo):
    """The highest release tag of the upstream repository, or '?' when GitHub does not answer."""
    out = git('ls-remote', '--tags', '--refs', f'https://github.com/{repo}.git')
    tags = [line.rsplit('/', 1)[-1] for line in out.splitlines()]
    tags = [t for t in tags if version(t)]
    return max(tags, key=version) if tags else '?'


def upstream_lead(upstream, fork, sha):
    """Commits on the upstream default branch that our fork commit lacks, or None."""
    head = git('ls-remote', '--symref', f'https://github.com/{upstream}.git', 'HEAD')
    m = re.search(r'refs/heads/(\S+)\s+HEAD', head)
    if not m:
        return None
    owner, name = fork.split('/')
    url = f'https://api.github.com/repos/{upstream}/compare/{m.group(1)}...{owner}:{name}:{sha}'
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.load(r).get('behind_by')
    except (OSError, ValueError):
        return None   # offline, rate limit, or our commit is not on GitHub yet


class Unanswered(Exception):
    """The upstream history could not be read completely."""


def clone(repo, into):
    """A clone of the upstream repository with history and trees but no file contents, so even a
    large one stays small. Its HEAD is the default branch."""
    path = into / repo.replace('/', '_')
    if not path.exists():
        r = subprocess.run(['git', 'clone', '--quiet', '--bare', '--filter=blob:none',
                            f'https://github.com/{repo}.git', str(path)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise Unanswered('git clone failed: ' + (r.stderr.strip().splitlines() or ['?'])[-1])
    return path


def touched(repo_clone, base, head, ours):
    """Upstream changes to our files from base to head: (commits upstream, report lines)."""
    # A base that is not on the default branch would make every commit look new. The bare
    # clone holds every branch, so a base that exists is not enough. It has to be an ancestor
    # of head.
    r = git_run('-C', str(repo_clone), 'merge-base', '--is-ancestor', base, head)
    if r.returncode == 1:
        raise Unanswered(f'{base} is not an ancestor of {head}')
    if r.returncode:
        raise Unanswered(f'{base}: ' + (r.stderr.strip().splitlines() or ['git failed'])[-1])
    ahead = int(git('-C', str(repo_clone), 'rev-list', '--count', f'{base}..{head}') or 0)
    lines = []
    for fn in sorted(ours):
        log = git('-C', str(repo_clone), 'log', '--abbrev=7', '--format=%h %cs %s',
                  f'{base}..{head}', '--', fn)
        lines += [f'  {fn}: {c}' for c in log.splitlines()]
    return ahead, lines


def vendored():
    """Report lines for the copied HDL, and whether something new needs a look. New means
    after the reviewed commit. Changes between the copy and the reviewed commit were looked at,
    they are listed under "known" and do not count. The few taken over are named in the README
    of the local folder."""
    lines, known, look = [], [], False
    tmp = tempfile.TemporaryDirectory(prefix='deps-status-')
    for name, repo, pinned, reviewed, local, there, other, extra in VENDORED:
        folder = ROOT / local
        ours = {f'{there}/{p.relative_to(folder)}'.lstrip('/') for p in folder.rglob('*')
                if p.is_file() and p.name not in ('README.md', 'LICENSE') + other}
        if folder.is_file():
            ours = {there}
        ours |= set(extra)
        err = None
        try:
            repo_clone = clone(repo, Path(tmp.name))
            ahead, hit = touched(repo_clone, reviewed, 'HEAD', ours)
            if pinned != reviewed:
                # an error here only concerns the known part, the new changes above stand
                try:
                    _, old = touched(repo_clone, pinned, reviewed, ours)
                except Unanswered as e:
                    old = [f'  {e}']
                if old:
                    known += [f'{name} ({pinned}..{reviewed}):'] + old
        except Unanswered as e:
            ahead, hit, err = 0, [], str(e)
        except (OSError, subprocess.TimeoutExpired) as e:
            ahead, hit, err = 0, [], f'git did not run ({e})'
        if err:
            lines.append(f'{name}: {err}')
            look = True
        elif hit:
            lines.append(f'{name}: new upstream changes to our files since {reviewed}:')
            lines += hit
            look = True
        else:
            lines.append(f'{name}: nothing new for our {len(ours)} files since {reviewed} '
                         f'({ahead} commits upstream)')
    tmp.cleanup()
    if known:
        lines += ['', "Known, looked at (copy..reviewed), what was taken over is in the folder's README:"] + known
    return lines, look


def main():
    args = set(sys.argv[1:])
    lines, look = vendored()
    report = '\n'.join(lines)
    print('Copied HDL against upstream:\n' + report)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write('## Copied HDL against upstream\n\n```\n' + report + '\n```\n')
    if '--vendored' in args:
        return 1 if look and '--ci' in args else 0
    print()
    rows = []
    for name, path, upstream, fork, remark in DEPS:
        pinned = git('-C', str(ROOT / path), 'describe', '--tags') or '?'
        newest = latest_release(upstream)
        base = re.sub(r'-\d+-g[0-9a-f]+$', '', pinned)   # the release a commit builds on
        if version(base) and version(newest) and version(newest) > version(base):
            state = f'newer release {newest}'
        elif newest == '?' or not version(base):
            state = 'unknown'
        else:
            state = 'up to date'
        # for our forks the release tag says little, what counts is what upstream added since
        if fork:
            lead = upstream_lead(upstream, fork, git('-C', str(ROOT / path), 'rev-parse', 'HEAD'))
            state += ', upstream ' + ('?' if lead is None else f'{lead} commits ahead')
        rows.append((name, pinned, newest, state, remark))

    # the toolchain has no git repository to ask, only the pinned name is shown
    with open(ROOT / 'tools.toml', 'rb') as f:
        arm = tomllib.load(f)['download']['arm']['version']
    rows.append(('Arm toolchain', arm, '-', 'check developer.arm.com', 'from tools.toml'))

    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print('  '.join(r[i].ljust(widths[i]) for i in range(4)) + '  ' + r[4])
    return 1 if look and '--ci' in args else 0


if __name__ == '__main__':
    sys.exit(main())
