"""Render the private SGLang inference workload.

demo   one replica pinned to one named GPU host; replaced in place (short outage).
fleet  many replicas spread across racks, one whole GPU each; replaced one at a time.

Both profiles share the same security posture: non-root, read-only filesystem, no
service-account token, no pod egress, no public Service, and a model that is
checksum-verified before the server starts.
"""
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from render_common import (POOL_LABEL, RACK_LABEL, immutable, is_count, name, obj,
                           profile_of, reject_unknown, require)

ROOT = Path(__file__).resolve().parents[1]
INFERENCE_PORT = 30000
METRICS_PORT = 30001
API_PORT = 30002        # fleet: the only port clients can reach
MAX_CONFIGMAP_BYTES = 700_000

APP_LABELS = {'app.kubernetes.io/name': 'sglang', 'app.kubernetes.io/part-of': 'acmecorp-demo'}
SYSTEM_NAMESPACES = ('default', 'kube-', 'cattle-', 'fleet-', 'gpu-operator', 'observability', 'argocd')
CPU = re.compile(r'[1-9]\d*m?')
MEMORY = re.compile(r'[1-9]\d*(?:Mi|Gi|Ti)')
CONTAINER_SECURITY = {
    'allowPrivilegeEscalation': False,
    'readOnlyRootFilesystem': True,
    'capabilities': {'drop': ['ALL']},
}

COMMON_SETTINGS = {
    'profile', 'release_id', 'namespace', 'model_id', 'model_revision', 'model_alias',
    'sglang_version', 'runtime_image', 'model_pvc', 'gpu_count', 'context_length',
    'max_running_requests', 'cpu', 'memory', 'gpu_memory_gib_minimum',
    'compatibility_evidence', 'pod_security_version',
}
FLEET_SETTINGS = {
    'replicas', 'minimum_racks', 'max_queued_requests', 'api_key_secret',
    'client_namespace', 'capacity_evidence',
}


# --- input checks ---------------------------------------------------------------------

def inventory_check(site, inventory):
    """The model must be one exact commit with a checksum for every file."""
    require(inventory['revision'] == site['model_revision']
            and inventory['model_id'] == site['model_id'], 'Model identity mismatch')
    require(re.fullmatch(r'[0-9a-f]{40}', inventory['revision']), 'Exact model commit required')
    files = inventory['files']
    require(isinstance(files, dict) and files, 'Model file checksum inventory is unresolved')
    require('config.json' in files and any(p.endswith('.safetensors') for p in files),
            'Config and safetensors weights required')
    require(any('tokenizer' in p for p in files), 'Tokenizer inventory required')
    for path, checksum in files.items():
        posix = PurePosixPath(path)
        require(not posix.is_absolute() and '..' not in posix.parts
                and '\\' not in path and ':' not in path, 'Unsafe model inventory path')
        require(re.fullmatch(r'[0-9a-f]{64}', checksum) and len(set(checksum)) > 1,
                'Invalid or placeholder model hash')


def check_site(site, inventory):
    """Validate everything before building any object."""
    fleet = profile_of(site) == 'fleet'
    reject_unknown(site, COMMON_SETTINGS | (FLEET_SETTINGS if fleet else {'gpu_node'}), 'site.json')
    for field in ('namespace', 'model_pvc', 'model_alias'):
        name(site[field])
    require(not site['namespace'].startswith(SYSTEM_NAMESPACES),
            'Inference needs its own namespace, not a system one')
    require(isinstance(site['release_id'], str) and site['release_id'], 'release_id must be text')
    require(isinstance(site['cpu'], str) and CPU.fullmatch(site['cpu'])
            and isinstance(site['memory'], str) and MEMORY.fullmatch(site['memory']),
            'cpu must look like "8" and memory like "96Gi"')
    immutable(site['runtime_image'])
    require(site.get('compatibility_evidence'), 'Compatibility evidence reference required')
    require(site['gpu_count'] == 1,
            'One whole GPU per replica; use an ADR and extended profile for tensor parallelism')
    require(re.fullmatch(r'v1\.\d+', site['pod_security_version']),
            'Pod Security version must match target Kubernetes minor')
    inventory_check(site, inventory)
    if fleet:
        check_fleet_site(site)
    else:
        require(site.get('gpu_node') and isinstance(site['gpu_node'], str),
                'Verified GPU node hostname required')
        require(is_count(site['context_length'], 128, 4096)
                and is_count(site['max_running_requests'], 1, 2), 'Demo capacity limits exceeded')


def check_fleet_site(site):
    require(is_count(site['replicas'], 2, 1000), 'Fleet needs at least 2 replicas')
    require(is_count(site['minimum_racks'], 2, site['replicas']),
            'Fleet must span at least 2 racks, and no more racks than replicas')
    require(site.get('capacity_evidence'),
            'Measured capacity evidence required before raising limits for a fleet')
    require(is_count(site['context_length'], 128, 32768)
            and is_count(site['max_running_requests'], 1, 64)
            and is_count(site['max_queued_requests'], 1, 1024), 'Fleet capacity limits exceeded')
    # Without keys, SGLang answers any caller that can reach it.
    name(site['api_key_secret'])
    name(site['client_namespace'])
    require(site['client_namespace'] != site['namespace'],
            'Client gateway must run in its own namespace')


def release_annotations(site, inventory):
    """Bind a rollout to its reviewed release, model identity and file inventory."""
    digest = hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest()
    return {'acmecorp.release': site['release_id'],
            'acmecorp.model-id': site['model_id'],
            'acmecorp.model-revision': site['model_revision'],
            'acmecorp.inventory-sha256': digest}


# --- pod ------------------------------------------------------------------------------

def server_arguments(site):
    arguments = [
        '--model-path', '/model',
        '--served-model-name', site['model_alias'],
        '--host', '0.0.0.0',
        '--port', str(INFERENCE_PORT),
        '--dtype', 'bfloat16',
        '--tp-size', '1',
        '--context-length', str(site['context_length']),
        '--max-running-requests', str(site['max_running_requests']),
        '--mem-fraction-static', '0.8',
        '--enable-metrics',
        '--reasoning-parser', 'qwen3',
        '--log-level', 'warning',
    ]
    if profile_of(site) == 'fleet':
        # A bounded queue rejects overload quickly instead of letting latency grow.
        arguments += ['--max-queued-requests', str(site['max_queued_requests'])]
        # Kubernetes expands $(NAME) in the container, so keys never appear in the manifest.
        arguments += ['--api-key', '$(SGLANG_API_KEY)',
                      '--admin-api-key', '$(SGLANG_ADMIN_API_KEY)']
    return arguments


def server_environment(site):
    environment = [{'name': key, 'value': value} for key, value in {
        'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1', 'HF_HOME': '/tmp/hf',
        'HOME': '/tmp', 'TRITON_CACHE_DIR': '/tmp/triton'}.items()]
    if profile_of(site) == 'fleet':
        for variable, key in (('SGLANG_API_KEY', 'api-key'),
                              ('SGLANG_ADMIN_API_KEY', 'admin-api-key')):
            environment.append({'name': variable, 'valueFrom': {
                'secretKeyRef': {'name': site['api_key_secret'], 'key': key}}})
    return environment


def server_container(site):
    resources = {'cpu': site['cpu'], 'memory': site['memory'], 'nvidia.com/gpu': '1'}
    health = {'httpGet': {'path': '/health', 'port': 'http'}}
    return {
        'name': 'sglang',
        'image': site['runtime_image'],
        'command': ['python3', '-m', 'sglang.launch_server'],
        'args': server_arguments(site),
        'ports': [{'name': 'http', 'containerPort': INFERENCE_PORT}],
        'env': server_environment(site),
        'resources': {'requests': resources, 'limits': dict(resources)},
        'securityContext': CONTAINER_SECURITY,
        'volumeMounts': [{'name': 'model', 'mountPath': '/model', 'readOnly': True},
                         {'name': 'tmp', 'mountPath': '/tmp'},
                         {'name': 'shm', 'mountPath': '/dev/shm'}],
        # Up to 30 minutes to load weights before Kubernetes gives up.
        'startupProbe': {**health, 'periodSeconds': 10, 'failureThreshold': 180, 'timeoutSeconds': 5},
        'readinessProbe': {**health, 'periodSeconds': 10, 'timeoutSeconds': 5},
        'livenessProbe': {**health, 'periodSeconds': 30, 'failureThreshold': 5, 'timeoutSeconds': 10},
    }


def metrics_container(site):
    """Monitoring gets its own port that can only return /metrics, never run inference."""
    return {
        'name': 'metrics-proxy',
        'image': site['runtime_image'],
        'command': ['python3', '/verify/metrics_proxy.py'],
        'ports': [{'name': 'metrics', 'containerPort': METRICS_PORT}],
        'securityContext': CONTAINER_SECURITY,
        'resources': {'requests': {'cpu': '50m', 'memory': '32Mi'},
                      'limits': {'cpu': '200m', 'memory': '128Mi'}},
        'volumeMounts': [{'name': 'verify', 'mountPath': '/verify', 'readOnly': True}],
        'readinessProbe': {'tcpSocket': {'port': 'metrics'}, 'periodSeconds': 10},
    }


def api_container(site):
    """Clients get inference paths only; SGLang's control endpoints are never exposed."""
    return {
        'name': 'api-proxy',
        'image': site['runtime_image'],
        'command': ['python3', '/verify/api_proxy.py'],
        'ports': [{'name': 'api', 'containerPort': API_PORT}],
        'securityContext': CONTAINER_SECURITY,
        'resources': {'requests': {'cpu': '250m', 'memory': '128Mi'},
                      'limits': {'cpu': '1', 'memory': '1Gi'}},
        'volumeMounts': [{'name': 'verify', 'mountPath': '/verify', 'readOnly': True}],
        'readinessProbe': {'tcpSocket': {'port': 'api'}, 'periodSeconds': 10},
    }


def verifier_container(site):
    """Hash every model file before the server may start."""
    return {
        'name': 'verify-model',
        'image': site['runtime_image'],
        'command': ['python3', '/verify/verify_model.py', '--root', '/model',
                    '--inventory', '/verify/model-files.json'],
        'securityContext': CONTAINER_SECURITY,
        'resources': {'requests': {'cpu': '1', 'memory': '256Mi'},
                      'limits': {'cpu': '2', 'memory': '1Gi'}},
        'volumeMounts': [{'name': 'model', 'mountPath': '/model', 'readOnly': True},
                         {'name': 'verify', 'mountPath': '/verify', 'readOnly': True}],
    }


def placement(site):
    """demo: one named host. fleet: any GPU host, evenly spread across racks."""
    if profile_of(site) == 'demo':
        return {'nodeSelector': {'kubernetes.io/hostname': site['gpu_node']}}
    return {
        'nodeSelector': {POOL_LABEL: 'gpu'},
        'tolerations': [{'key': 'nvidia.com/gpu', 'operator': 'Exists', 'effect': 'NoSchedule'}],
        'topologySpreadConstraints': [{
            'maxSkew': 1,
            'topologyKey': RACK_LABEL,
            'whenUnsatisfiable': 'DoNotSchedule',
            # Ignore failed or drained racks so replicas can move to healthy ones.
            'nodeTaintsPolicy': 'Honor',
            'labelSelector': {'matchLabels': APP_LABELS},
            # Balance each release on its own; old pods must not skew a rollout.
            'matchLabelKeys': ['pod-template-hash'],
        }],
    }


def pod_spec(site):
    return {
        'automountServiceAccountToken': False,
        **placement(site),
        'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001,
                            'fsGroup': 10001, 'seccompProfile': {'type': 'RuntimeDefault'}},
        'terminationGracePeriodSeconds': 120,
        'initContainers': [verifier_container(site)],
        'containers': [server_container(site), metrics_container(site),
                       *([api_container(site)] if profile_of(site) == 'fleet' else [])],
        'volumes': [
            {'name': 'model', 'persistentVolumeClaim': {'claimName': site['model_pvc'], 'readOnly': True}},
            {'name': 'tmp', 'emptyDir': {'sizeLimit': '16Gi'}},
            {'name': 'shm', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '8Gi'}},
            {'name': 'verify', 'configMap': {'name': 'model-verification'}},
        ],
    }


# --- cluster objects ------------------------------------------------------------------

def deployment(site, inventory):
    if profile_of(site) == 'fleet':
        replicas = site['replicas']
        # GPUs are not over-provisioned, so replace in place: one down, none extra.
        strategy = {'type': 'RollingUpdate', 'rollingUpdate': {'maxUnavailable': 1, 'maxSurge': 0}}
    else:
        replicas, strategy = 1, {'type': 'Recreate'}
    spec = {
        'replicas': replicas,
        'strategy': strategy,
        # Kubernetes calls a rollout failed after 10 minutes by default, but hashing and
        # loading the model may take 30. Match the startup probe plus hashing time.
        'progressDeadlineSeconds': 2700,
        'selector': {'matchLabels': APP_LABELS},
        'template': {'metadata': {'labels': APP_LABELS,
                                  'annotations': release_annotations(site, inventory)},
                     'spec': pod_spec(site)},
    }
    return obj('Deployment', 'sglang', site['namespace'], spec, api='apps/v1')


def network_policies(site):
    """Deny everything, then open one narrow path per kind of client."""
    api, ns = 'networking.k8s.io/v1', site['namespace']

    def allow(policy_name, client_namespace, client_label, port):
        return obj('NetworkPolicy', policy_name, ns, {
            'podSelector': {'matchLabels': APP_LABELS},
            'policyTypes': ['Ingress'],
            'ingress': [{
                'from': [{'namespaceSelector': {'matchLabels': {
                              'kubernetes.io/metadata.name': client_namespace}},
                          'podSelector': {'matchLabels': {client_label: 'true'}}}],
                'ports': [{'protocol': 'TCP', 'port': port}]}]}, api=api)

    policies = [
        # No egress rule exists anywhere: the model is pre-staged, nothing is downloaded.
        obj('NetworkPolicy', 'default-deny', ns,
            {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']}, api=api),
        allow('sglang-clients', 'observability', 'acmecorp.metrics-client', METRICS_PORT),
    ]
    if profile_of(site) == 'fleet':
        policies.append(allow('sglang-gateway', site['client_namespace'],
                              'acmecorp.inference-client', API_PORT))
    return policies


def services(site):
    ns = site['namespace']
    ports = [{'name': 'http', 'port': INFERENCE_PORT, 'targetPort': 'http'},
             {'name': 'metrics', 'port': METRICS_PORT, 'targetPort': 'metrics'}]
    if profile_of(site) == 'fleet':
        ports.append({'name': 'api', 'port': API_PORT, 'targetPort': 'api'})
    return [
        obj('Service', 'sglang', ns, {
            'type': 'ClusterIP', 'selector': APP_LABELS, 'ports': ports}),
        # Headless: DNS returns every pod, so Prometheus scrapes each replica instead of
        # one picked at random by the load-balanced Service above.
        obj('Service', 'sglang-metrics', ns, {
            'type': 'ClusterIP', 'clusterIP': 'None', 'selector': APP_LABELS,
            'ports': [{'name': 'metrics', 'port': METRICS_PORT, 'targetPort': 'metrics'}]}),
    ]


def workload(site, inventory):
    """Return every workload object, or raise ValueError before building any."""
    check_site(site, inventory)
    ns = site['namespace']
    inventory_text = json.dumps(inventory, sort_keys=True)
    require(len(inventory_text.encode()) < MAX_CONFIGMAP_BYTES,
            'Inventory too large for ConfigMap; use a reviewed artifact-volume extension')

    def script(filename):
        return (ROOT / 'scripts' / filename).read_text(encoding='utf-8')

    level, version = 'restricted', site['pod_security_version']
    pod_security = {f'pod-security.kubernetes.io/{mode}': level for mode in ('enforce', 'audit', 'warn')}
    pod_security.update({f'pod-security.kubernetes.io/{mode}-version': version
                         for mode in ('enforce', 'audit', 'warn')})

    items = [
        obj('Namespace', ns, labels=pod_security),
        obj('ConfigMap', 'model-verification', ns, data={
            'model-files.json': inventory_text,
            'verify_model.py': script('verify_model.py'),
            'metrics_proxy.py': script('metrics_proxy.py'),
            **({'api_proxy.py': script('api_proxy.py')} if profile_of(site) == 'fleet' else {})}),
        *network_policies(site),
        *services(site),
    ]
    if profile_of(site) == 'fleet':
        items.append(obj('PodDisruptionBudget', 'sglang', ns, {
            'maxUnavailable': 1,
            'selector': {'matchLabels': APP_LABELS},
            # A crashed replica must not block a node drain.
            'unhealthyPodEvictionPolicy': 'AlwaysAllow'}, api='policy/v1'))
    items.append(deployment(site, inventory))
    return items
