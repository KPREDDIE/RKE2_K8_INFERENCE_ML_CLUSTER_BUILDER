"""Deploy the rendered manifests to a DISPOSABLE cluster and prove they behave.

Unit tests check what the renderers write. This checks what Kubernetes does with it.

  api    the API server and vendor CRDs accept every object, and reject unsafe ones
  node   a real pod starts, verifies its model, answers, and is network-isolated
  fleet  the real scheduler places replicas on simulated GPU hosts across racks
  rke2   audit log, secret encryption and etcd ownership on a real RKE2 host

What is NOT real: there is no GPU, no model and no SGLang. A stub server answers, GPU
counts are patched onto nodes, and most fleet hosts are simulated with kwok. The cluster
must be single-node and run on this machine. See README.md in this folder.
"""
import argparse
import base64
import copy
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / 'acmecorp-native-llm-inference-platform' / 'assets' / 'build-kit'
sys.path[:0] = [str(KIT / 'scripts'), str(KIT / 'tests')]
import render  # noqa: E402
from render_common import POOL_LABEL, RACK_LABEL  # noqa: E402
from test_fleet import fleet_inputs  # noqa: E402
from test_kit import HASH, inventory_fixture, site_fixture  # noqa: E402

NS = 'acmecorp-inference'
RACKS = ('r1', 'r2', 'r3')


class Harness:
    def __init__(self, args, temp):
        self.args, self.temp = args, temp
        self.results = []
        self.image = args.image
        self.model = args.model_dir
        self.inventory = self.make_model()

    # --- plumbing ---

    def kubectl(self, *command, stdin=None, check=True):
        result = subprocess.run(['kubectl', '--context', self.args.context, *command],
                                input=stdin, capture_output=True, text=True, timeout=300)
        if check and result.returncode:
            raise RuntimeError(result.stderr.strip()[:1500])
        return result

    def get(self, *command):
        return json.loads(self.kubectl('get', *command, '-o', 'json').stdout)

    def apply(self, items, *flags, check=True):
        text = json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': items})
        return self.kubectl('apply', '--validate=strict', *flags, '-f', '-', stdin=text, check=check)

    def dry_run(self, items, check=True):
        return self.apply(items, '--dry-run=server', check=check)

    def wait(self, description, condition, timeout=180):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(1)
        raise RuntimeError('Timed out waiting for ' + description)

    def test(self, name, operation):
        started = time.monotonic()
        try:
            detail, status = operation() or '', 'PASS'
        except Exception as error:   # keep going: one failure must not hide the others
            detail, status = f'{type(error).__name__}: {error}', 'FAIL'
        seconds = round(time.monotonic() - started, 1)
        self.results.append({'name': name, 'status': status, 'seconds': seconds, 'detail': detail})
        print(f'{status}  {name:34} {seconds:6}s  {detail}', flush=True)

    # --- fixtures ---

    def make_model(self):
        """A tiny fake model directory with a matching checksum inventory."""
        self.model.mkdir(parents=True, exist_ok=True)
        inventory = inventory_fixture()
        inventory['files'] = {}
        for filename in ('config.json', 'tokenizer.json', 'model.safetensors'):
            content = f'synthetic {filename}'.encode()
            (self.model / filename).write_bytes(content)
            (self.model / filename).chmod(0o644)
            inventory['files'][filename] = hashlib.sha256(content).hexdigest()
        self.model.chmod(0o755)
        return inventory

    def small(self, site):
        """Shrink requests to fit a test machine, and use the stub image."""
        site.update(runtime_image=self.image, cpu='100m', memory='256Mi')
        return site

    def demo_site(self):
        return self.small(dict(site_fixture(), gpu_node=self.args.node))

    def fleet_site(self, replicas):
        # Every GPU is used on purpose so that one replica must land on the real host.
        return self.small(dict(fleet_inputs()['site'], replicas=replicas))

    def workload(self, site):
        items = copy.deepcopy(render.workload(site, self.inventory))
        for item in items:
            if item['kind'] == 'Deployment':
                # The verifier asks for one CPU, too much for a small shared machine.
                verifier = item['spec']['template']['spec']['initContainers'][0]
                verifier['resources']['requests']['cpu'] = '50m'
                for container in item['spec']['template']['spec']['containers'][1:]:
                    container['resources']['requests']['cpu'] = '20m'
        return items

    def reset_namespace(self, access='ReadOnlyMany'):
        """Fresh inference namespace with a bound model volume."""
        self.kubectl('delete', 'namespace', NS, '--ignore-not-found', '--wait=true')
        self.kubectl('delete', 'pv', 'smoke-model', '--ignore-not-found', '--wait=true')
        namespace = next(i for i in self.workload(self.demo_site()) if i['kind'] == 'Namespace')
        size = {'storage': '1Gi'}
        self.apply([namespace,
                    {'apiVersion': 'v1', 'kind': 'PersistentVolume', 'metadata': {'name': 'smoke-model'},
                     'spec': {'capacity': size, 'accessModes': [access], 'storageClassName': '',
                              'persistentVolumeReclaimPolicy': 'Retain',
                              'hostPath': {'path': str(self.model), 'type': 'Directory'}}},
                    {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
                     'metadata': {'name': 'acmecorp-model', 'namespace': NS},
                     'spec': {'accessModes': [access], 'storageClassName': '', 'volumeName': 'smoke-model',
                              'resources': {'requests': size}}}])

    def set_gpus(self, node, count):
        patch = json.dumps({'status': {'capacity': {'nvidia.com/gpu': str(count)},
                                       'allocatable': {'nvidia.com/gpu': str(count)}}})
        self.kubectl('patch', 'node', node, '--subresource=status', '--type=merge', '-p', patch)

    def add_simulated_host(self, name, rack, gpus):
        labels = {'kubernetes.io/hostname': name, 'simulated': 'true'}
        if gpus:
            labels.update({POOL_LABEL: 'gpu', RACK_LABEL: rack})
        node = {'apiVersion': 'v1', 'kind': 'Node',
                'metadata': {'name': name, 'labels': labels,
                             'annotations': {'kwok.x-k8s.io/node': 'fake'}},
                # Exactly the taint the cluster renderer puts on GPU pools.
                'spec': {'taints': [{'key': 'nvidia.com/gpu', 'value': 'present', 'effect': 'NoSchedule'}]}}
        self.apply([node])
        size = {'cpu': '128', 'memory': '1Ti', 'pods': '250', 'nvidia.com/gpu': str(gpus)}
        version = self.get('node', self.args.node)['status']['nodeInfo']['kubeletVersion']
        self.kubectl('patch', 'node', name, '--subresource=status', '--type=merge', '-p', json.dumps(
            {'status': {'capacity': size, 'allocatable': size, 'nodeInfo': {
                'kubeletVersion': version, 'architecture': 'amd64', 'operatingSystem': 'linux',
                'bootID': '', 'containerRuntimeVersion': '', 'kernelVersion': '', 'kubeProxyVersion': '',
                'machineID': '', 'osImage': 'simulated', 'systemUUID': ''}}}))

    def client(self, namespace, label, code):
        """Run a one-shot Python client pod; return True if its code exits 0."""
        name = 'client-' + secrets.token_hex(3)
        self.apply([{'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace}},
                    {'apiVersion': 'v1', 'kind': 'Pod',
                     'metadata': {'name': name, 'namespace': namespace, 'labels': label},
                     'spec': {'restartPolicy': 'Never', 'automountServiceAccountToken': False,
                              'nodeSelector': {'kubernetes.io/hostname': self.args.node},
                              'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001,
                                                  'seccompProfile': {'type': 'RuntimeDefault'}},
                              'containers': [{'name': 'client', 'image': self.image,
                                              'command': ['python3', '-c', code],
                                              'securityContext': {'allowPrivilegeEscalation': False,
                                                                  'capabilities': {'drop': ['ALL']}}}]}}])

        def phase():
            return self.get('-n', namespace, 'pod', name)['status'].get('phase')
        self.wait('client pod', lambda: phase() in ('Succeeded', 'Failed'), 90)
        return phase() == 'Succeeded'

    def can_connect(self, namespace, label, port, address=None):
        address = address or self.get('-n', NS, 'service', 'sglang')['spec']['clusterIP']
        code = f'import socket; socket.create_connection(("{address}", {port}), 4).close()'
        return self.client(namespace, label, code)

    def run_smoke(self, site, pod, expected, token=None, remote=30000):
        """Run the operator's real smoke.py through a real port-forward."""
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        folder = Path(tempfile.mkdtemp(dir=self.temp))
        (folder / 'site.json').write_text(json.dumps(site))
        (folder / 'model-files.json').write_text(json.dumps(self.inventory))
        command = [sys.executable, str(KIT / 'scripts' / 'smoke.py'), '--context', self.args.context,
                   '--site', str(folder / 'site.json'), '--endpoint', f'http://127.0.0.1:{port}',
                   '--output', str(folder / 'evidence.json')]
        if token:
            (folder / 'token').write_text(token)
            command += ['--auth-file', str(folder / 'token')]
        tunnel = subprocess.Popen(['kubectl', '--context', self.args.context, '-n', NS, 'port-forward',
                                   '--address', '127.0.0.1', f'pod/{pod}', f'{port}:{remote}'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def listening():
                with socket.socket() as s:
                    return s.connect_ex(('127.0.0.1', port)) == 0
            self.wait('port-forward', listening, 30)
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        finally:
            tunnel.terminate()
            tunnel.wait()
        checks = json.loads((folder / 'evidence.json').read_text())['checks']
        failed = [c['name'] for c in checks if c['status'] != 'PASS']
        if result.returncode or failed or len(checks) != expected:
            raise RuntimeError(f'smoke.py: {len(checks)} checks, failed {failed}: {result.stderr[-300:]}')
        return f'{len(checks)}/{len(checks)} operator checks passed'

    def pods(self):
        return [p for p in self.get('-n', NS, 'pods', '-l', 'app.kubernetes.io/name=sglang')['items']
                if not p['metadata'].get('deletionTimestamp')]

    def rack_counts(self):
        racks = {n['metadata']['name']: n['metadata']['labels'].get(RACK_LABEL)
                 for n in self.get('nodes')['items']}
        counts = {}
        for pod in self.pods():
            rack = racks.get(pod['spec'].get('nodeName'))
            counts[rack] = counts.get(rack, 0) + 1
        return counts

    def rollout(self, timeout=240):
        self.kubectl('-n', NS, 'rollout', 'status', 'deployment/sglang', f'--timeout={timeout}s')

    # --- api tier ---

    def api_tier(self):
        self.reset_namespace()
        data = fleet_inputs()
        demo_cluster = json.loads((KIT / 'config' / 'elemental.json').read_text())
        demo_cluster.update(seed_image='example.invalid/seed@sha256:' + HASH, compatibility_evidence='test',
                            ssh_public_key='ssh-ed25519 TEST')
        for pool in demo_cluster['pools']:
            pool['install_device'] = '/dev/disk/by-id/test-' + pool['name']

        def accepted(items):
            self.dry_run(items)
            return f'{len(items)} objects accepted'

        self.kubectl('create', 'namespace', 'fleet-default', check=False)
        self.kubectl('create', 'namespace', 'observability', check=False)
        self.test('api-demo-workload', lambda: accepted(self.workload(self.demo_site())))
        self.test('api-fleet-workload', lambda: accepted(self.workload(self.fleet_site(24))))
        self.test('api-demo-cluster', lambda: accepted(render.elemental(demo_cluster)))
        self.test('api-fleet-cluster', lambda: accepted(render.elemental(data['elemental'])))
        self.test('api-platform-files', self.platform_files)
        self.test('api-rejects-typo', self.typo_rejected)
        self.test('api-rejects-privileged-pod', self.privileged_rejected)

    def platform_files(self):
        for file in ('platform/namespaces.yaml', 'observability/alerts.yaml'):
            self.kubectl('apply', '--dry-run=server', '--validate=strict', '-f', str(KIT / file))
        return 'namespaces and alert rules accepted'

    def typo_rejected(self):
        """Control: proves the acceptance tests above can actually fail."""
        items = render.elemental(fleet_inputs()['elemental'])
        items[-1]['spec']['rkeConfig']['upgradeStrategy']['workerConcurrencyy'] = '1'
        result = self.dry_run(items[-1:], check=False)
        if result.returncode == 0 or 'workerConcurrencyy' not in result.stderr:
            raise RuntimeError('A misspelled field was accepted')
        return 'unknown field refused by the server'

    def privileged_rejected(self):
        pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': 'bad', 'namespace': NS},
               'spec': {'hostNetwork': True, 'containers': [
                   {'name': 'bad', 'image': self.image, 'securityContext': {'privileged': True}}]}}
        result = self.dry_run([pod], check=False)
        if result.returncode == 0 or 'violates PodSecurity' not in result.stderr:
            raise RuntimeError('A privileged pod was admitted to the inference namespace')
        return 'refused by Pod Security admission'

    # --- node tier ---

    def node_tier(self):
        self.set_gpus(self.args.node, 1)
        self.add_simulated_host('sim-server', None, 0)
        site = self.demo_site()

        def rollout():
            self.apply(self.workload(site))
            self.rollout()
            return 'model verified, both containers Ready'
        self.test('node-demo-rollout', rollout)
        self.test('node-operator-smoke',
                  lambda: self.run_smoke(site, self.pods()[0]['metadata']['name'], 13))
        self.test('node-stranger-blocked', self.stranger_blocked)
        self.test('node-scraper-metrics-only', self.scraper_metrics_only)
        self.test('node-no-egress', self.no_egress)
        self.test('node-tampered-model-blocked', self.tampered_model)

    def stranger_blocked(self):
        for port in (30000, 30001):
            if self.can_connect('smoke-client', {'app': 'stranger'}, port):
                raise RuntimeError(f'Unlabelled client reached port {port}')
        return 'ports 30000 and 30001 both refused'

    def scraper_metrics_only(self):
        label = {'acmecorp.metrics-client': 'true'}
        if not self.can_connect('observability', label, 30001):
            raise RuntimeError('Approved scraper cannot reach metrics')
        if self.can_connect('observability', label, 30000):
            raise RuntimeError('Scraper can reach inference')
        return '30001 open, 30000 refused'

    def no_egress(self):
        api = self.get('service', 'kubernetes')['spec']['clusterIP']
        code = f'import socket; socket.create_connection(("{api}", 443), 4).close()'
        if not self.client('smoke-client', {}, code):
            raise RuntimeError('Control failed: an ordinary pod should reach the API server')
        if self.client(NS, {}, code):
            raise RuntimeError('A pod in the inference namespace has egress')
        return 'inference namespace cannot reach the API server; control pod can'

    def tampered_model(self):
        weights = self.model / 'model.safetensors'
        original = weights.read_bytes()
        weights.write_bytes(b'tampered')
        try:
            self.kubectl('-n', NS, 'delete', 'pod', '-l', 'app.kubernetes.io/name=sglang', '--now')

            def verifier_failed():
                return any(state.get('terminated', {}).get('exitCode') == 1
                           for pod in self.pods()
                           for status in pod['status'].get('initContainerStatuses', [])
                           for state in (status.get('state', {}), status.get('lastState', {})))
            self.wait('verifier to reject the model', verifier_failed, 90)
            if any(c.get('started') for p in self.pods() for c in p['status'].get('containerStatuses', [])):
                raise RuntimeError('Server started despite a changed model')
        finally:
            weights.write_bytes(original)
        return 'verifier exit 1; server never started'

    # --- fleet tier ---

    def fleet_tier(self):
        """24 GPUs in 3 racks (one of them on the real host), later grown to 96."""
        self.reset_namespace()
        self.kubectl('label', 'node', self.args.node, f'{POOL_LABEL}=gpu', f'{RACK_LABEL}=r1', '--overwrite')
        self.set_gpus(self.args.node, 1)
        for rack in RACKS:
            self.add_simulated_host(f'sim-gpu-{rack}-0', rack, 7 if rack == 'r1' else 8)
        api_key, admin_key = secrets.token_hex(24), secrets.token_hex(24)
        self.kubectl('-n', NS, 'create', 'secret', 'generic', 'sglang-api-keys',
                     f'--from-literal=api-key={api_key}', f'--from-literal=admin-api-key={admin_key}')
        site = self.fleet_site(24)

        def rollout():
            self.apply(self.workload(site))
            self.rollout()
            counts = self.rack_counts()
            if counts != {rack: 8 for rack in RACKS}:
                raise RuntimeError(f'Uneven placement: {counts}')
            return f'24 replicas placed {counts}'

        def operator_smoke():
            real = next(p for p in self.pods() if p['spec']['nodeName'] == self.args.node)
            return self.run_smoke(site, real['metadata']['name'], 16, token=api_key, remote=30002)

        self.test('fleet-rollout-and-spread', rollout)
        self.test('fleet-operator-smoke', operator_smoke)
        self.test('fleet-gateway-api-port-only', self.gateway_port_only)
        self.test('fleet-scrape-every-replica', self.every_replica_discoverable)
        self.test('fleet-scale-to-64', self.scale_out)
        self.test('fleet-rack-loss', self.rack_loss)

    def gateway_port_only(self):
        """The gateway reaches the filtered API port, never SGLang itself."""
        real = next(p for p in self.pods() if p['spec']['nodeName'] == self.args.node)
        label, address = {'acmecorp.inference-client': 'true'}, real['status']['podIP']
        if not self.can_connect('inference-gateway', label, 30002, address):
            raise RuntimeError('Gateway cannot reach the API port')
        if self.can_connect('inference-gateway', label, 30000, address):
            raise RuntimeError('Gateway can reach SGLang directly')
        return '30002 open, 30000 refused'

    def every_replica_discoverable(self):
        slices = self.get('-n', NS, 'endpointslices', '-l', 'kubernetes.io/service-name=sglang-metrics')
        found = sum(bool(e['conditions'].get('ready')) for s in slices['items'] for e in s.get('endpoints') or [])
        allowed = self.get('-n', NS, 'pdb', 'sglang')['status']['disruptionsAllowed']
        if found != 24 or allowed != 1:
            raise RuntimeError(f'{found} endpoints, {allowed} disruptions allowed')
        return '24 metrics endpoints; disruption budget allows 1'

    def scale_out(self):
        """Add nine more 8-GPU hosts, as if racking new servers, then grow the service."""
        for rack in RACKS:
            for index in (1, 2, 3):
                self.add_simulated_host(f'sim-gpu-{rack}-{index}', rack, 8)
        self.apply(self.workload(self.fleet_site(64)))
        self.rollout()
        counts = self.rack_counts()
        if sum(counts.values()) != 64 or max(counts.values()) - min(counts.values()) > 1:
            raise RuntimeError(f'Uneven placement: {counts}')
        return f'64 replicas placed {counts}'

    def rack_loss(self):
        """Taint every host in one rack as unreachable, as Kubernetes does on power loss."""
        lost = [n['metadata']['name'] for n in self.get('nodes', '-l', f'{RACK_LABEL}=r3')['items']]
        self.kubectl('taint', 'node', *lost, 'smoke/rack-down=true:NoExecute', '--overwrite')

        def recovered():
            counts = self.rack_counts()
            return set(counts) == {'r1', 'r2'} and sum(counts.values()) == 64
        self.wait('replicas to leave the failed rack', recovered, 180)
        self.rollout()
        return f'64 replicas recovered on {self.rack_counts()}'

    # --- rke2 tier ---

    def rke2_tier(self):
        self.test('rke2-audit-log', self.audit_log)
        self.test('rke2-secrets-encrypted', self.secrets_encrypted)

    def audit_log(self):
        """An access to a secret is recorded; its value is not."""
        value, name = secrets.token_hex(16), 'audit-canary-' + secrets.token_hex(3)
        self.kubectl('-n', NS, 'create', 'secret', 'generic', name, f'--from-literal=key={value}')
        self.kubectl('-n', NS, 'get', 'secret', name, '-o', 'yaml')
        log = self.args.rke2_data_dir / 'server' / 'logs' / 'audit.log'
        self.wait('audit events', lambda: log.read_text().count(name) >= 2, 30)
        text = log.read_text()
        if value in text or base64.b64encode(value.encode()).decode() in text:
            raise RuntimeError('Secret value leaked into the audit log')
        events = [json.loads(line) for line in text.splitlines() if name in line]
        verbs = {e['verb'] for e in events}
        if {e['level'] for e in events} != {'Metadata'} or not {'create', 'get'} <= verbs:
            raise RuntimeError('Unexpected audit level or missing events')
        return f'{len(events)} events recorded, value absent, mode {oct(log.stat().st_mode & 0o777)}'

    def secrets_encrypted(self):
        """Read the raw etcd files: a stored secret must not appear in clear text."""
        value = 'canary-' + secrets.token_hex(16)
        self.kubectl('-n', NS, 'create', 'secret', 'generic', 'etcd-canary-' + secrets.token_hex(3),
                     f'--from-literal=key={value}')
        self.kubectl('-n', NS, 'create', 'configmap', 'etcd-control', f'--from-literal=key=control-{value[7:]}')
        folder = self.args.rke2_data_dir / 'server' / 'db' / 'etcd'

        def on_disk(needle):
            return any(needle.encode() in f.read_bytes() for f in folder.rglob('*') if f.is_file())
        self.wait('control value on disk', lambda: on_disk('control-' + value[7:]), 60)
        if on_disk(value):
            raise RuntimeError('Secret stored in clear text')
        owner = folder.owner()
        if owner != 'etcd' or folder.stat().st_mode & 0o077:
            raise RuntimeError(f'etcd directory owned by {owner}, mode {oct(folder.stat().st_mode)}')
        return 'ciphertext only (a ConfigMap control is readable); directory etcd:0700'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--context', required=True)
    parser.add_argument('--disposable', action='store_true', required=True,
                        help='Confirm this cluster can be destroyed; the test deletes and creates objects')
    parser.add_argument('--tiers', default='api', help='Comma list of api,node,fleet,rke2')
    parser.add_argument('--image', default='registry.invalid/sglang-stub@sha256:' + HASH,
                        help='Digest reference printed by build_stub_image.py (node and fleet tiers)')
    parser.add_argument('--node', default='', help='Name of the one real node')
    parser.add_argument('--model-dir', type=Path, default=Path('/var/lib/acmecorp-smoke-model'))
    parser.add_argument('--rke2-data-dir', type=Path, default=Path('/var/lib/rancher/rke2'))
    parser.add_argument('--output', type=Path, required=True, help='New JSON evidence file')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output exists; choose a new file')
    tiers = args.tiers.split(',')
    if set(tiers) == {'api'}:
        args.node = args.node or 'any-node'   # objects are only dry-run
    elif not args.node:
        parser.error('--node is required for the node, fleet and rke2 tiers')
    os.umask(0o022)
    with tempfile.TemporaryDirectory() as temp:
        harness = Harness(args, temp)
        for tier in tiers:
            {'api': harness.api_tier, 'node': harness.node_tier, 'fleet': harness.fleet_tier,
             'rke2': harness.rke2_tier}[tier]()
        server = json.loads(harness.kubectl('version', '-o', 'json').stdout)['serverVersion']['gitVersion']
    failed = sum(r['status'] == 'FAIL' for r in harness.results)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        'schema_version': 1, 'server_version': server, 'tiers': tiers,
        'simulated': ['GPU capacity', 'SGLang (stub server)', 'model weights', 'fleet hosts (kwok)'],
        'tests': harness.results, 'failed': failed}, indent=2) + '\n')
    print(f'{len(harness.results) - failed}/{len(harness.results)} cluster smoke tests passed on {server}')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
