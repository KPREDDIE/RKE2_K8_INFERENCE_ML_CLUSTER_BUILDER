"""Post-deployment smoke test: is the reviewed release really the one serving, safely?

Reads cluster state with kubectl and sends a few tiny synthetic prompts. It never changes
the cluster and never saves prompts, answers, tokens or raw errors. Runs 13 checks for the
demo profile and 16 for the fleet profile, and exits non-zero if any fails.

A pass is NOT production acceptance: performance, recovery, network-isolation and model
quality tests are separate (see runbooks/day1-deploy-test.md).
"""
import argparse
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from http_transport import NoRedirect, fetch, fetch_status  # noqa: F401 (NoRedirect: public API)
from render import inventory_check, release_annotations
from render_common import POOL_LABEL, RACK_LABEL, profile_of
from render_workload import APP_LABELS, network_policies

LOOPBACK = ('127.0.0.1', 'localhost', '::1')
SHARED_ACCESS = {'ReadOnlyMany', 'ReadWriteMany'}
CANARY = 'SMOKE_OK'


# --- pure checks on API objects -------------------------------------------------------

def ready(item):
    conditions = item.get('status', {}).get('conditions', [])
    return any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in conditions)


def nodes_ok(data, minimum):
    items = data.get('items', [])
    return len(items) >= minimum and all(ready(item) for item in items)


def versions_ok(data, expected_minor):
    """Every kubelet must run the reviewed Kubernetes minor, e.g. 'v1.36'."""
    versions = [n.get('status', {}).get('nodeInfo', {}).get('kubeletVersion', '')
                for n in data.get('items', [])]
    return bool(versions) and all(v.startswith(expected_minor + '.') for v in versions)


def gpus_on(node):
    return int(node.get('status', {}).get('allocatable', {}).get('nvidia.com/gpu', '0'))


def pods_ok(data, digest):
    """Require ready, non-terminating pods whose every container runs the exact digest."""
    items = data.get('items', [])
    return bool(items) and all(
        ready(pod) and not pod.get('metadata', {}).get('deletionTimestamp')
        and bool(pod.get('status', {}).get('containerStatuses'))
        and all(c.get('ready') and c.get('imageID', '').endswith(digest)
                for c in pod['status']['containerStatuses'])
        for pod in items)


def namespace_ok(namespace, version):
    labels = namespace.get('metadata', {}).get('labels', {})
    prefix = 'pod-security.kubernetes.io/enforce'
    return labels.get(prefix) == 'restricted' and labels.get(prefix + '-version') == version


def policies_ok(data, expected):
    """Live policies must be exactly the reviewed ones.

    NetworkPolicies add up, so a single extra permissive policy would undo the rest.
    """
    live = {p['metadata']['name']: p['spec'] for p in data.get('items', [])}
    return live == {p['metadata']['name']: p['spec'] for p in expected}


def services_private(data):
    items = data.get('items', [])
    return bool(items) and all(
        s['spec'].get('type', 'ClusterIP') == 'ClusterIP' and not s['spec'].get('externalIPs')
        for s in items)


def volume_ok(claim, shared):
    """Bound, and mountable from many hosts when several replicas share it."""
    status = claim.get('status', {})
    return status.get('phase') == 'Bound' and (
        not shared or bool(SHARED_ACCESS & set(status.get('accessModes', []))))


def deployment_ok(deployment, expected, replicas):
    spec, status = deployment['spec'], deployment.get('status', {})
    observed = spec.get('template', {}).get('metadata', {}).get('annotations', {})
    desired = spec.get('replicas', 1)
    return (all(observed.get(key) == value for key, value in expected.items())
            and desired == replicas
            and status.get('observedGeneration', 0) >= deployment['metadata']['generation']
            and status.get('updatedReplicas', 0) == desired
            and status.get('availableReplicas', 0) == desired)


def spread_ok(pods, nodes, minimum_racks):
    """Replicas sit in enough racks, and no rack holds more than its fair share plus one."""
    rack_of = {n['metadata']['name']: n['metadata'].get('labels', {}).get(RACK_LABEL)
               for n in nodes.get('items', [])}
    counts = {}
    for pod in pods.get('items', []):
        rack = rack_of.get(pod['spec'].get('nodeName'))
        if not rack:
            return False
        counts[rack] = counts.get(rack, 0) + 1
    return len(counts) >= minimum_racks and max(counts.values()) - min(counts.values()) <= 1


def completion_ok(data, alias):
    choices = data.get('choices') or [{}]
    content = choices[0].get('message', {}).get('content')
    return (data.get('model') == alias and choices[0].get('finish_reason') == 'stop'
            and isinstance(content, str) and content.strip() == CANARY)


def stream_ok(raw, alias):
    """Reassemble a server-sent-event stream and require a clean finish."""
    text, finished, done = '', False, False
    for line in raw.decode().splitlines():
        if not line.startswith('data: '):
            continue
        if line[6:] == '[DONE]':
            done = True
            continue
        event = json.loads(line[6:])
        if event.get('model') != alias or 'error' in event:
            return False
        for choice in event.get('choices', []):
            text += choice.get('delta', {}).get('content') or ''
            finished = finished or choice.get('finish_reason') == 'stop'
    return done and finished and text.strip() == CANARY


def valid_endpoint(url):
    """Only the operator's localhost tunnel may use plain HTTP."""
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Endpoint must not contain credentials, query or fragment')
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in LOOPBACK):
        raise ValueError('TLS required except loopback port-forward')
    if not parsed.hostname:
        raise ValueError('Endpoint hostname missing')
    return url.rstrip('/')


# --- running the checks ---------------------------------------------------------------

class Smoke:
    def __init__(self, args, site, inventory, headers):
        self.args, self.site, self.headers = args, site, headers
        self.base = valid_endpoint(args.endpoint)
        self.namespace, self.alias = site['namespace'], site['model_alias']
        self.fleet = profile_of(site) == 'fleet'
        self.replicas = site['replicas'] if self.fleet else 1
        self.expected = release_annotations(site, inventory)
        self.digest = site['runtime_image'].split('@')[1]
        self.results = []

    def kube(self, *parts):
        command = ['kubectl', '--context', self.args.context, '--request-timeout=20s', *parts, '-o', 'json']
        result = subprocess.run(command, capture_output=True, text=True, timeout=25, check=True)
        return json.loads(result.stdout)

    def in_namespace(self, *parts):
        return self.kube('-n', self.namespace, *parts)

    def request(self, path, payload=None):
        # A child process enforces the deadline, even against DNS or a trickling stream.
        return fetch(self.base + path, self.headers, payload, self.args.request_deadline)

    def record(self, label, operation):
        started = time.monotonic()
        try:
            passed = bool(operation())
        except Exception:
            # Never persist an error body, token, model output or kubectl stderr.
            passed = False
        self.results.append({'name': label, 'status': 'PASS' if passed else 'FAIL',
                             'elapsed_ms': round((time.monotonic() - started) * 1000)})

    # Checks that need more than one line.

    def gpu_capacity(self):
        if self.fleet:
            nodes = self.kube('get', 'nodes', '-l', f'{POOL_LABEL}=gpu').get('items', [])
            return sum(gpus_on(node) for node in nodes if ready(node)) >= self.site['replicas']
        node = self.kube('get', 'node', self.site['gpu_node'])
        return ready(node) and gpus_on(node) >= self.site['gpu_count']

    def pods(self):
        return self.in_namespace('get', 'pods', '-l', 'app.kubernetes.io/name=sglang')

    def serving_pods(self):
        """Right image, right release, right volume, and checksums verified at start-up."""
        pods = self.pods()
        return (len(pods.get('items', [])) == self.replicas and pods_ok(pods, self.digest)
                and all(self.pod_identity_ok(p) for p in pods['items']))

    def pod_identity_ok(self, pod):
        annotations = pod.get('metadata', {}).get('annotations', {})
        spec = pod.get('spec', {})
        if any(annotations.get(key) != value for key, value in self.expected.items()):
            return False
        if not self.fleet and spec.get('nodeName') != self.site['gpu_node']:
            return False
        model_mounted = any(
            v.get('name') == 'model'
            and v.get('persistentVolumeClaim', {}).get('claimName') == self.site['model_pvc']
            for v in spec.get('volumes', []))
        verified = any(
            c.get('name') == 'verify-model' and c.get('imageID', '').endswith(self.digest)
            and c.get('state', {}).get('terminated', {}).get('exitCode') == 0
            for c in pod.get('status', {}).get('initContainerStatuses', []))
        return model_mounted and verified

    def disruption_budget(self):
        budget = self.in_namespace('get', 'poddisruptionbudget', 'sglang')
        return (budget['spec'].get('maxUnavailable') == 1
                and budget['spec'].get('selector') == {'matchLabels': APP_LABELS}
                and budget.get('status', {}).get('expectedPods') == self.replicas)

    def access_control(self):
        """No key: inference refused. Client key: control endpoints do not exist."""
        def status(path, payload=None, headers=None):
            return fetch_status(self.base + path, headers or {}, payload, self.args.request_deadline)
        return (status('/v1/models') == 401
                and status('/v1/chat/completions', self.prompt()) == 401
                and all(status(path, None, self.headers) == 404
                        for path in ('/server_info', '/get_server_info', '/flush_cache')))

    def prompt(self, stream=False):
        return {'model': self.alias,
                'messages': [{'role': 'user', 'content': f'Reply with exactly {CANARY} and nothing else.'}],
                'temperature': 0, 'max_tokens': 32, 'stream': stream,
                'chat_template_kwargs': {'enable_thinking': False}}

    def run(self):
        site, namespace = self.site, self.namespace
        completions = '/v1/chat/completions'

        # Platform
        self.record('nodes-ready', lambda: nodes_ok(self.kube('get', 'nodes'), self.args.minimum_nodes))
        self.record('kubernetes-version',
                    lambda: versions_ok(self.kube('get', 'nodes'), site['pod_security_version']))
        self.record('gpu-node-capacity', self.gpu_capacity)
        # Security boundary
        self.record('namespace-restricted',
                    lambda: namespace_ok(self.kube('get', 'namespace', namespace), site['pod_security_version']))
        self.record('network-policies', lambda: policies_ok(
            self.in_namespace('get', 'networkpolicies'), network_policies(site)))
        self.record('services-private', lambda: services_private(self.in_namespace('get', 'services')))
        # Release identity
        self.record('model-volume-bound',
                    lambda: volume_ok(self.in_namespace('get', 'pvc', site['model_pvc']), self.fleet))
        self.record('serving-pods-and-digest', self.serving_pods)
        self.record('deployment-current',
                    lambda: deployment_ok(self.in_namespace('get', 'deployment', 'sglang'), self.expected, self.replicas))
        # Service behaviour
        self.record('model-discovery', lambda: any(
            m.get('id') == self.alias for m in json.loads(self.request('/v1/models')).get('data', [])))
        self.record('completion-canary',
                    lambda: completion_ok(json.loads(self.request(completions, self.prompt())), self.alias))
        self.record('streaming-canary',
                    lambda: stream_ok(self.request(completions, self.prompt(stream=True)), self.alias))
        self.record('sglang-metrics',
                    lambda: bool(re.search(rb'^sglang[:_][^\n]+', self.request('/metrics'), re.M)))
        if self.fleet:
            self.record('rack-spread', lambda: spread_ok(
                self.pods(), self.kube('get', 'nodes'), site['minimum_racks']))
            self.record('disruption-budget', self.disruption_budget)
            self.record('access-control', self.access_control)
        return self.results


def read_token(path):
    token = path.read_text(encoding='utf-8').strip()
    if not token or '\n' in token or '\r' in token:
        raise ValueError('Invalid token file')
    return token


def configure(args):
    """Validate everything before the first network call."""
    base = valid_endpoint(args.endpoint)
    site = json.loads(args.site.read_text(encoding='utf-8-sig'))
    inventory_path = args.inventory or args.site.parent / 'model-files.json'
    inventory = json.loads(inventory_path.read_text(encoding='utf-8-sig'))
    inventory_check(site, inventory)
    if not 1 <= args.request_deadline <= 300:
        raise ValueError('Request deadline must be 1-300 seconds')
    image = site['runtime_image']
    if not isinstance(image, str) or not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', image):
        raise ValueError('Resolved runtime image required')
    if args.minimum_nodes < 2:
        raise ValueError('Baseline expects separate server and GPU worker')
    headers = {}
    if args.auth_file:
        headers['Authorization'] = 'Bearer ' + read_token(args.auth_file)
    elif urlsplit(base).hostname not in LOOPBACK:
        raise ValueError('Remote endpoint requires an auth file')
    elif profile_of(site) == 'fleet':
        raise ValueError('Fleet profile requires --auth-file')
    if args.output.exists():
        raise ValueError('Evidence file exists; choose a new output')
    return Smoke(args, site, inventory, headers)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--context', required=True, help='kubectl context of the workload cluster')
    parser.add_argument('--site', required=True, type=Path, help='The reviewed site.json')
    parser.add_argument('--endpoint', required=True, help='Base URL without /v1')
    parser.add_argument('--auth-file', type=Path, help='File holding the API key; required for fleet')
    parser.add_argument('--inventory', type=Path, help='Defaults to model-files.json beside --site')
    parser.add_argument('--request-deadline', type=float, default=60, help='Total seconds per HTTP call (1-300)')
    parser.add_argument('--minimum-nodes', type=int, default=2)
    parser.add_argument('--output', required=True, type=Path, help='New JSON evidence file')
    args = parser.parse_args()
    try:
        smoke = configure(args)
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.exit(2, f'Invalid configuration: {error}\n')

    checks = smoke.run()
    failures = sum(c['status'] == 'FAIL' for c in checks)
    report = {'schema_version': 2, 'release_id': smoke.site['release_id'],
              'profile': profile_of(smoke.site), 'expected_identity': smoke.expected,
              'context': args.context, 'checks': checks, 'failed_checks': failures,
              'content_stored': False,
              'scope': 'cluster reads plus small synthetic requests; not production acceptance'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(report, indent=2) + '\n')
    for check in checks:
        print(f'{check["status"]}  {check["name"]}')
    print(f'{len(checks) - failures}/{len(checks)} smoke checks passed; evidence: {args.output}')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
