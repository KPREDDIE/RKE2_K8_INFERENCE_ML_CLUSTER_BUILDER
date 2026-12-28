"""Offline checks: pins, syntax, Markdown links, unit tests and overwrite protection.

Uses only the standard library. Server-side schema checks live in tools/cluster_smoke.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'acmecorp-native-llm-inference-platform'
KIT=SKILL/'assets/build-kit'


def check_pins():
    """Shipped defaults must match the pinned baseline, and the baseline must be compatible."""
    failures=[]
    def read(path):return json.loads((KIT/path).read_text(encoding='utf-8'))
    baseline=read('versions/candidates.json')
    model=read('config/model-files.json')
    sys.path.insert(0,str(KIT/'scripts'))
    import compat
    failures+=['Incompatible pins: '+problem for problem in compat.check_kit()]
    for folder in ('config','config/fleet'):
        site=read(folder+'/site.json');elemental=read(folder+'/elemental.json')
        if elemental['rke2_version']!=baseline['rke2'] or site['sglang_version']!=baseline['sglang']:
            failures.append(folder+': version differs from versions/candidates.json')
        identity=(baseline['model']['id'],baseline['model']['revision'])
        if (site['model_id'],site['model_revision'])!=identity or (model['model_id'],model['revision'])!=identity:
            failures.append(folder+': model identity differs from versions/candidates.json')
        if site['pod_security_version']!='v'+compat.line_of(baseline['rke2']):
            failures.append(folder+': Pod Security minor differs from RKE2')
    return failures


def anchors(file):
    """GitHub-style heading anchors in a Markdown file."""
    text=re.sub(r'^```.*?^```','',file.read_text(encoding='utf-8'),flags=re.M|re.S)
    return {re.sub(r'[^\w\- ]','',h.lower()).strip().replace(' ','-') for h in re.findall(r'^#+ (.+)$',text,re.M)}


def check_links():
    """Every relative link, heading anchor and alert runbook reference must resolve."""
    failures=[]
    documents=[ROOT/'README.md',ROOT/'VALIDATION.md',*(ROOT/'tools').rglob('*.md'),*SKILL.rglob('*.md')]
    links=[(f,f.parent,l) for f in documents for l in re.findall(r'\]\(([^)\s]+)\)',f.read_text(encoding='utf-8'))]
    alerts=KIT/'observability/alerts.yaml'
    links+=[(alerts,KIT,l) for l in re.findall(r'runbook: "([^"]+)"',alerts.read_text(encoding='utf-8'))]
    for file,base,link in links:
        if '://' in link:continue
        path,_,anchor=link.partition('#')
        target=base/path if path else file
        if not target.exists() or (anchor and target.suffix=='.md' and anchor not in anchors(target)):
            failures.append(f'Broken link: {file.relative_to(ROOT)} -> {link}')
    return failures


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    failures=[];count=0
    failures+=check_pins()
    for file in [ROOT/'buildspec.json', * (ROOT/'tools').rglob('*.py')]:
        if file.suffix=='.json':json.loads(file.read_text(encoding='utf-8'))
        else:compile(file.read_text(encoding='utf-8'),str(file),'exec')
        count+=1
    for file in SKILL.rglob('*'):
        if not file.is_file() or '__pycache__' in file.parts:continue
        if file.suffix=='.json':
            json.loads(file.read_text(encoding='utf-8'));count+=1
        if file.suffix=='.py':
            compile(file.read_text(encoding='utf-8'),str(file),'exec');count+=1
    failures+=check_links()
    proc=subprocess.run([sys.executable,'-m','unittest','discover','-s',str(KIT/'tests'),'-v'],capture_output=True,text=True)
    print(proc.stdout+proc.stderr)
    if proc.returncode:failures.append('Offline test suite failed')
    for mode in ('elemental','workload'):
        # Unresolved supplied configuration must fail before creating any output.
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)/'must-not-exist.json'
            result=subprocess.run([sys.executable,str(KIT/'scripts/render.py'),mode,'--output',str(out)],capture_output=True,text=True)
            if result.returncode!=2 or out.exists():failures.append('Unresolved config did not fail closed: '+mode)
    import tempfile
    with tempfile.TemporaryDirectory() as temporary:
        temporary=Path(temporary)
        for script,flag,target in [('scaffold.py','--output',temporary/'kit'),('install.py','--destination',temporary/'skill')]:
            command=[sys.executable,str(SKILL/'scripts'/script),flag,str(target)]
            first=subprocess.run(command,capture_output=True,text=True)
            marker=target/'preserve.txt'
            if first.returncode==0:marker.write_text('preserve existing work',encoding='utf-8')
            second=subprocess.run(command,capture_output=True,text=True)
            if first.returncode!=0 or second.returncode!=2 or not marker.exists() or marker.read_text()!='preserve existing work':
                failures.append('Copy/refusal validation failed: '+script)
        copied=subprocess.run([sys.executable,'-m','unittest','discover','-s',str(temporary/'kit/tests')],capture_output=True,text=True)
        if copied.returncode:failures.append('Generated standalone kit tests failed')
    print('Scaffold/install and overwrite-protection checks completed')
    print(f'Parsed/compiled {count} JSON/Python files; checked local Markdown links')
    if failures:
        print('\n'.join(failures));return 1
    print('Offline artifact validation PASS; no live cluster contacted')
    return 0


if __name__=='__main__':raise SystemExit(main())
