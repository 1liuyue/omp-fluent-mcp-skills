#!/usr/bin/env python3
"""Self-check for the ansys-license-recovery skill.

Default: static checks + state-classifier tests against captured lmstat outputs.
--live : additionally run the skill's own step 1/2/3/5 PowerShell blocks verbatim
         against this machine (headless Fluent probe; brief license checkout).
"""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SKILL = SKILL_DIR / 'SKILL.md'
REF = SKILL_DIR / 'references' / 'recurrence.md'
IMPL = SKILL_DIR / 'references' / 'windows-local-flexnet.md'
FIXTURES = Path(__file__).resolve().parent / 'fixtures'
LICENSE_LOG = Path('C:/ProgramData/AnsysLmd/license.log')


def powershell():
    exe = shutil.which('powershell.exe') or shutil.which('pwsh.exe')
    if not exe:
        raise SystemExit('powershell.exe / pwsh.exe not found on PATH')
    return exe


def code_blocks(text):
    return re.findall(r'```powershell\r?\n(.*?)\r?\n```', text, re.S)


def block_with(text, marker):
    hits = [b for b in code_blocks(text) if marker in b]
    assert len(hits) == 1, 'marker %r matched %d code blocks (want 1)' % (marker, len(hits))
    return hits[0]


def run_ps(script, timeout=300):
    with tempfile.TemporaryDirectory(prefix='ansys-skill-') as td:
        f = Path(td) / 'run.ps1'
        # BOM makes PowerShell 5.1 read the UTF-8 script correctly.
        f.write_text('[Console]::OutputEncoding=[System.Text.Encoding]::UTF8\n' + script,
                     encoding='utf-8-sig')
        return subprocess.run([powershell(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
                               '-File', str(f)],
                              capture_output=True, text=True, timeout=timeout,
                              encoding='utf-8', errors='replace')


def test_static():
    text = SKILL.read_text(encoding='utf-8')
    m = re.match(r'^---\r?\n(.*?)\r?\n---\r?\n', text, re.S)
    assert m, 'frontmatter missing'
    import yaml
    d = yaml.safe_load(m.group(1))
    assert d['name'] == 'ansys-license-recovery' and len(d['description']) > 40
    print('PASS  frontmatter (name=%s, description=%d chars)' % (d['name'], len(d['description'])))

    pointers = 0
    for f in (SKILL, REF, IMPL):
        for link in re.findall(r'`(references/[^`]+)`', f.read_text(encoding='utf-8')):
            assert (f.parent / link).exists(), '%s -> %s missing' % (f.name, link)
            pointers += 1
    assert (FIXTURES / 'lmstat-daemon-down.txt').exists()
    print('PASS  %d reference pointers + fixtures resolve' % pointers)

    all_blocks = ([(SKILL.name, i, b) for i, b in enumerate(code_blocks(text), 1)] +
                  [(REF.name, i, b) for i, b in enumerate(code_blocks(REF.read_text(encoding='utf-8')), 1)] +
                  [(IMPL.name, i, b) for i, b in enumerate(code_blocks(IMPL.read_text(encoding='utf-8')), 1)])
    with tempfile.TemporaryDirectory(prefix='ansys-skill-') as td:
        tmp = Path(td)
        paths = []
        for name, i, body in all_blocks:
            p = (tmp / ('%s_%d.ps1' % (name.replace('.', '_'), i))).resolve()
            p.write_text(body, encoding='utf-8-sig')
            paths.append(p)
        lines = ['$bad=$false']
        for p in paths:
            lines += ["$f='%s'" % str(p).replace("'", "''"),
                      '$t=$null; $e=$null',
                      '[System.Management.Automation.Language.Parser]::ParseFile($f,[ref]$t,[ref]$e)|Out-Null',
                      "if($e.Count){Write-Output ('FAIL '+(Split-Path -Leaf $f));"
                      " $e|ForEach-Object{Write-Output ('  line '+$_.Extent.StartLineNumber+': '+$_.Message)};"
                      " $bad=$true}else{Write-Output ('OK   '+(Split-Path -Leaf $f))}"]
        lines.append('if($bad){exit 1}')
        runner = (tmp / 'parse.ps1').resolve()
        runner.write_text('\n'.join(lines), encoding='utf-8-sig')
        r = subprocess.run([powershell(), '-NoProfile', '-ExecutionPolicy', 'Bypass',
                            '-File', str(runner)], capture_output=True, text=True, timeout=180,
                           encoding='utf-8', errors='replace')
        print(r.stdout.strip())
        assert r.returncode == 0, 'PowerShell syntax errors'
    probe = block_with(IMPL.read_text(encoding='utf-8'), 'PROBE_EXITCODE=')
    impl = IMPL.read_text(encoding='utf-8')
    assert "('runs\\license-recovery-'" not in impl, 'evidence still targets the workspace runs/ root'
    assert 'Refusing license evidence under the workspace runs/ root' in impl
    assert "$PORT = '1055@localhost'" in impl
    assert '$PORT = if ($env:ANSYSLMD_LICENSE_FILE)' not in impl
    assert 'Shared_Web_License_Server' in text
    assert "MMdd-HHmm" in impl and "MMdd-HHmmss" in impl
    assert "$ProjectSlug-license-" in impl
    assert 'WaitForExit($probeTimeoutSeconds * 1000)' in probe, 'probe lacks finite timeout'
    assert '3ddp -g -t1' in probe, 'probe must remain headless single-core'
    assert '$probeTimeoutSeconds = 120' in probe, 'probe timeout must remain bounded at 120 seconds'
    assert 'taskkill.exe /PID $p.Id /T /F' in probe, 'probe timeout lacks owned process-tree cleanup'
    assert '-WindowStyle Hidden -Wait -PassThru' not in probe, 'probe uses unbounded Start-Process -Wait'
    print('PASS  bounded probe timeout + owned process-tree cleanup')
    print('PASS  %d PowerShell code blocks parse' % len(all_blocks))


def test_classifier():
    text = SKILL.read_text(encoding='utf-8') + "\n" + IMPL.read_text(encoding='utf-8')
    classifier = block_with(text, 'BRANCH=')
    cases = [('lmstat-daemon-down.txt', 'DAEMON_EXITED', True),
             ('lmstat-online.txt', 'ONLINE', True),
             ('lmstat-server-down.txt', 'SERVICE_DOWN', True),
             ('lmstat-online.txt', 'HOSTID_MISMATCH', False),
             ('lmstat-unknown.txt', 'UNKNOWN', True)]
    for filename, expected, hostid_match in cases:
        with tempfile.TemporaryDirectory(prefix='ansys-skill-') as td:
            run = Path(td)
            shutil.copyfile(FIXTURES / filename, run / 'lmstat.txt')
            preamble = f"$runDir = '{str(run).replace(chr(39), chr(39) * 2)}'\n$hostidMatch = ${str(hostid_match).lower()}\n"
            r = run_ps(preamble + classifier, timeout=60)
            m = re.search(r'BRANCH=(\w+)', r.stdout)
            assert m, 'no BRANCH in output: %s %s' % (r.stdout, r.stderr)
            assert m.group(1) == expected, '%s: got %s want %s' % (filename, m.group(1), expected)
            print('PASS  classifier %-26s -> %s' % (filename, m.group(1)))


def test_live():
    text = SKILL.read_text(encoding='utf-8') + "\n" + IMPL.read_text(encoding='utf-8')
    b1 = block_with(text, '$candidates =')
    b2 = block_with(text, 'HOSTID_LOCAL=')
    b3 = block_with(text, 'BRANCH=')
    b5 = block_with(text, 'PROBE_EXITCODE=')
    script = '\n'.join([
        b1,
        'Write-Output ("RUN_DIR=" + $runDir)',
        b2,
        b3,
        'if ($BRANCH -ne "ONLINE") { Write-Output ("LIVE_SKIP_PROBE: BRANCH=" + $BRANCH); exit 2 }',
        b5,
        'Write-Output ("ERR_SIZE=" + (Get-Item -LiteralPath (Join-Path $runDir "fluent-check.err")).Length)',
        'Write-Output ("PROBE_PROCESS_ALIVE=" + [bool](Get-Process -Id $p.Id -ErrorAction SilentlyContinue))',
    ])
    r = run_ps(script, timeout=300)
    out = r.stdout
    print('--- live skill output (tail) ---')
    print('\n'.join(out.strip().splitlines()[-35:]))
    if r.stderr.strip():
        print('--- stderr ---')
        print(r.stderr.strip()[-800:])
    assert r.returncode == 0, 'live run exit=%s (BRANCH not ONLINE?)' % r.returncode
    assert 'BRANCH=ONLINE' in out, 'classifier did not report ONLINE'
    assert 'HOSTID_LOCAL=' in out and 'MATCH=True' in out, 'Host ID comparison missing/false'
    assert 'PROBE_EXITCODE=0' in out, 'Fluent probe exit code not 0'
    assert 'PROBE_PROCESS_ALIVE=False' in out, 'probe root process left behind'
    assert 'ERR_SIZE=0' in out, 'fluent-check.err not empty'

    run_dir = Path(re.search(r'RUN_DIR=(.+)', out).group(1).strip())
    for f in ('inventory.json', 'lmstat.txt', 'integrity.json', 'license-check.jou'):
        assert (run_dir / f).exists(), '%s missing in %s' % (f, run_dir)
    inv = (run_dir / 'inventory.json').read_text(encoding='utf-8-sig')
    assert 'FEATURE' not in inv and 'licenses issued' not in inv, 'inventory leaked license data'

    trns = sorted(run_dir.glob('*.trn'))
    assert trns, 'no Fluent transcript'
    trn = trns[-1].read_bytes().decode('gbk', errors='replace')
    assert 'Welcome to ANSYS Fluent' in trn, 'no Fluent welcome banner'
    assert 'Auto-Transcript Stop Time' in trn, 'transcript did not end cleanly'

    log = LICENSE_LOG.read_bytes().decode('gbk', errors='replace')
    assert 'OUT:' in log[-6000:] and 'IN:' in log[-6000:], 'no checkout/return in license.log'
    print('PASS  live end-to-end: %s' % run_dir)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', action='store_true', help='also run the verbatim skill blocks on this machine')
    args = ap.parse_args()
    test_static()
    test_classifier()
    if args.live:
        test_live()
    else:
        print('SKIP  live test (pass --live)')
    print('ALL TESTS PASSED')


if __name__ == '__main__':
    main()
