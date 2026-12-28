"""Fleet profile and version-compatibility regression tests. Offline; synthetic fixtures."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_kit import FakeCluster, HASH, ROOT, inventory_fixture, run_smoke
import api_proxy
import compat
import prepare
import render
import smoke


def fleet_inputs():
    """The shipped fleet config with every null replaced by an obviously fake value."""
    data = prepare.load_inputs(ROOT / 'config' / 'fleet')
    data['model-files'] = inventory_fixture()
    data['site'].update(runtime_image='example.invalid/sglang@sha256:' + HASH,
                        compatibility_evidence='test', capacity_evidence='test')
    elemental = data['elemental']
    elemental.update(seed_image='example.invalid/seed@sha256:' + HASH, compatibility_evidence='test',
                     cis_host_image_evidence='test', ssh_public_key='ssh-ed25519 TEST',
                     api_endpoint='api.fleet.example.internal',
                     location={'region': 'test-metro', 'zone': 'test-ibx'})
    elemental['etcd_backup'].update(endpoint='s3.example.internal', bucket='etcd', region='test',
                                    credential_name='cattle-global-data:test')
    for pool in elemental['pools']:
        if 'install_device' in pool:
            pool['install_device'] = '/dev/disk/by-id/test-' + pool['name']
        else:
            pool['identical_hardware_evidence'] = 'test'
    return data


def pool(data, name):
    return next(p for p in data['elemental']['pools'] if p['name'] == name)


def find(items, kind, name=None):
    return next(i for i in items if i['kind'] == kind and name in (None, i['metadata']['name']))


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.versions, self.rules = compat.load(compat.CANDIDATES), compat.load(compat.RULES)

    def test_shipped_pins_work_together(self):
        self.assertEqual(compat.check(self.versions, self.rules), [])

    def test_previous_october_pins_are_rejected(self):
        # The combination this kit used to ship: RKE2 newer than Rancher and Argo CD support.
        self.versions.update(rke2='v1.37.1+rke2r1', rancher='v2.15.2', argo_cd='v3.5.4')
        problems = ' '.join(compat.check(self.versions, self.rules))
        self.assertIn('rancher v2.15.2 supports Kubernetes 1.34 to 1.36', problems)
        self.assertIn('argo_cd v3.5.4 supports Kubernetes 1.33 to 1.36', problems)

    def test_next_upgrade_target_is_accepted(self):
        self.versions.update(rke2='v1.37.3+rke2r1', rancher='v2.16.0')
        self.assertEqual(compat.check(self.versions, self.rules), [])

    def test_unknown_line_newer_patch_and_vulnerable_release_fail_closed(self):
        for change in ({'argo_cd': 'v9.0.0'}, {'rke2': 'v1.36.8+rke2r1'}, {'sglang': '0.5.9'}):
            with self.subTest(change):
                self.assertTrue(compat.check({**self.versions, **change}, self.rules))
        with self.assertRaises(ValueError):
            compat.parse('v1.37.0-rc1+rke2r1')


class FleetInputTests(unittest.TestCase):
    def assertBlocked(self, data, text):
        problems = '\n'.join(prepare.check_inputs(data))
        self.assertIn(text, problems)

    def test_shipped_template_is_valid_once_filled(self):
        self.assertEqual(prepare.check_inputs(fleet_inputs()), [])

    def test_shipped_template_lists_every_missing_input(self):
        problems = prepare.check_inputs(prepare.load_inputs(ROOT / 'config' / 'fleet'))
        for field in ('site.capacity_evidence', 'elemental.api_endpoint', 'elemental.etcd_backup.bucket',
                      'elemental.location.zone', 'elemental.pools[5].identical_hardware_evidence'):
            self.assertIn('Resolve ' + field, problems)

    def test_quorum_and_rack_rules(self):
        data = fleet_inputs()
        data['elemental']['pools'].remove(pool(data, 'server-r3'))
        self.assertBlocked(data, '3 or 5 server hosts')
        data = fleet_inputs()
        pool(data, 'server-r3')['rack'] = 'r1'
        self.assertBlocked(data, 'majority of servers')

    def test_capacity_keeps_one_spare_gpu_host(self):
        data = fleet_inputs()
        # 32 GPUs per rack. Lose one host: 24 + 25 + 25, because racks must stay even.
        data['site']['replicas'] = 74
        self.assertEqual(prepare.check_inputs(data), [])
        data['site']['replicas'] = 75
        self.assertBlocked(data, 'only 74 can be placed evenly')

    def test_unsafe_disk_selection_is_refused(self):
        data = fleet_inputs()
        pool(data, 'gpu-r1')['install_device_selector'].pop('smaller_than')
        self.assertBlocked(data, 'name, larger_than and smaller_than')
        data = fleet_inputs()
        shared = pool(data, 'gpu-r1')
        shared.pop('install_device_selector')
        shared['install_device'] = '/dev/disk/by-id/one-serial-number'
        self.assertBlocked(data, 'not both')
        for change in ({'name': '/dev/nvme0n1p1'}, {'smaller_than': '999Ti'},
                       {'larger_than': '2Ti', 'smaller_than': '400Gi'}):
            data = fleet_inputs()
            pool(data, 'gpu-r1')['install_device_selector'].update(change)
            with self.subTest(change):
                self.assertBlocked(data, 'Pool gpu-r1')
        for disk in ('/dev/disk/by-id/', '/dev/disk/by-id/x-part1', '/dev/disk/by-id/test-server-r2'):
            data = fleet_inputs()
            pool(data, 'server-r1')['install_device'] = disk
            with self.subTest(disk):
                self.assertTrue(prepare.check_inputs(data))

    def test_backup_and_workload_values_are_checked(self):
        for section, change in (('etcd_backup', {'schedule': 'never'}), ('etcd_backup', {'schedule': 5}),
                                ('etcd_backup', {'endpoint_ca': '/etc/ssl/ca.crt'}),
                                ('etcd_backup', {'credential_name': 'fleet-default:x'}),
                                ('site', {'cpu': 'banana'}), ('site', {'memory': -1}),
                                ('site', {'release_id': 7}), ('site', {'namespace': 'kube-system'})):
            data = fleet_inputs()
            (data['site'] if section == 'site' else data['elemental'][section]).update(change)
            with self.subTest(change):
                self.assertTrue(prepare.check_inputs(data))

    def test_parallel_upgrades_need_more_spare_room(self):
        data = fleet_inputs()
        data['elemental']['gpu_upgrade_concurrency'] = 2    # 16 + 17 + 17 while two are down
        self.assertBlocked(data, 'only 50 can be placed evenly')

    def test_uneven_racks_limit_the_total(self):
        self.assertEqual(prepare.placeable({'r1': 8, 'r2': 64, 'r3': 64}), 26)
        self.assertEqual(prepare.placeable({'r1': 0, 'r2': 8, 'r3': 8}), 16)

    def test_misspelled_setting_and_weak_audit_are_refused(self):
        data = fleet_inputs()
        data['site']['api_key_secrett'] = 'x'
        self.assertBlocked(data, 'Unknown setting in site.json: api_key_secrett')
        data = fleet_inputs()
        data['elemental']['audit_log']['max_age_days'] = 7
        self.assertBlocked(data, 'below the CIS minimum')

    def test_incompatible_rke2_blocks_the_bundle(self):
        data = fleet_inputs()
        data['elemental']['rke2_version'] = 'v1.37.1+rke2r1'
        data['site']['pod_security_version'] = 'v1.37'
        self.assertBlocked(data, 'rancher')

    def test_wrong_types_are_reported_not_raised(self):
        for path, value in (('replicas', '64'), ('replicas', True), ('context_length', 1.5)):
            data = fleet_inputs()
            data['site'][path] = value
            with self.subTest(path=path, value=value):
                self.assertTrue(prepare.check_inputs(data))


class FleetRenderTests(unittest.TestCase):
    def setUp(self):
        self.data = fleet_inputs()
        self.cluster = render.elemental(self.data['elemental'])
        self.work = render.workload(self.data['site'], self.data['model-files'])

    def test_cluster_is_hardened_audited_and_backed_up(self):
        spec = find(self.cluster, 'Cluster')['spec']
        settings = spec['rkeConfig']['machineGlobalConfig']
        self.assertEqual(settings['profile'], 'cis')
        self.assertEqual(spec['defaultPodSecurityAdmissionConfigurationTemplateName'], 'rancher-restricted')
        self.assertIn('kind: Policy', settings['audit-policy-file'])
        self.assertIn('audit-log-maxage=30', settings['kube-apiserver-arg'])
        self.assertFalse(spec['rkeConfig']['etcd']['s3']['skipSSLVerify'])
        self.assertEqual(spec['rkeConfig']['chartValues']['rke2-canal']['flannel']['backend'], 'wireguard')
        self.assertEqual(spec['rkeConfig']['upgradeStrategy']['controlPlaneConcurrency'], '1')

    def test_pools_carry_rack_labels_and_gpu_taint(self):
        pools = find(self.cluster, 'Cluster')['spec']['rkeConfig']['machinePools']
        self.assertEqual({p['labels']['acmecorp.io/rack'] for p in pools}, {'r1', 'r2', 'r3'})
        for item in pools:
            self.assertEqual('taints' in item, item['labels']['acmecorp.io/pool'] == 'gpu')
            self.assertEqual(item['unhealthyNodeTimeout'], '0s')

    def test_shared_registration_has_unique_host_names(self):
        registration = find(self.cluster, 'MachineRegistration', 'acmecorp-fleet-gpu-r1')
        self.assertIn('${Product/SerialNumber}', registration['spec']['machineName'])
        self.assertEqual(len(registration['spec']['config']['elemental']['install']['device-selector']), 3)

    def test_api_keys_come_from_a_secret_only(self):
        container = find(self.work, 'Deployment')['spec']['template']['spec']['containers'][0]
        self.assertIn('$(SGLANG_ADMIN_API_KEY)', container['args'])
        self.assertEqual(sum('valueFrom' in e for e in container['env']), 2)
        self.assertFalse([i for i in self.work if i['kind'] == 'Secret'])

    def test_every_replica_is_scraped_and_rollout_needs_no_spare_gpu(self):
        self.assertEqual(find(self.work, 'Service', 'sglang-metrics')['spec']['clusterIP'], 'None')
        deployment = find(self.work, 'Deployment')['spec']
        self.assertEqual(deployment['strategy']['rollingUpdate'], {'maxUnavailable': 1, 'maxSurge': 0})
        # Kubernetes' 10-minute default would mark a normal model load as failed.
        self.assertGreater(deployment['progressDeadlineSeconds'], 1800)


class ApiProxyTests(unittest.TestCase):
    """Real sockets: a stand-in SGLang behind the real proxy."""
    def setUp(self):
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.send_response(200 if self.headers.get('Authorization') == 'Bearer k' else 401)
                self.end_headers()
                self.wfile.write(self.path.encode() + b'|' + body)
            do_GET = do_POST = answer
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        self.proxy = api_proxy.Server(('127.0.0.1', 0), api_proxy.Handler)
        for server in (self.upstream, self.proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        patcher = patch.object(api_proxy, 'UPSTREAM', self.upstream.server_address)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection(*self.proxy.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, response.read()

    def test_inference_passes_and_keeps_authentication(self):
        self.assertEqual(self.call('POST', '/v1/chat/completions', 'hi', Authorization='Bearer k'),
                         (200, b'/v1/chat/completions|hi'))
        self.assertEqual(self.call('GET', '/v1/models')[0], 401)

    def test_control_paths_and_tricks_are_refused(self):
        for method, path in (('GET', '/server_info'), ('GET', '/get_server_info'), ('POST', '/flush_cache'),
                             ('POST', '/update_weights_from_disk'), ('GET', '/v1/models/../../server_info'),
                             ('GET', '//server_info'), ('GET', '/v1/models?x=/server_info'),
                             ('GET', 'http://127.0.0.1/server_info'), ('POST', '/v1/models')):
            with self.subTest(path):
                self.assertEqual(self.call(method, path, Authorization='Bearer k')[0], 404)

    def test_oversized_and_chunked_bodies_are_refused(self):
        self.assertEqual(self.call('POST', '/v1/completions', **{'Content-Length': str(2**30)})[0], 413)
        self.assertEqual(self.call('POST', '/v1/completions', iter([b'x']),
                                   **{'Transfer-Encoding': 'chunked'})[0], 411)


class FleetSmokeTests(unittest.TestCase):
    def setUp(self):
        self.data = fleet_inputs()
        self.data['site'].update(replicas=6)
        labels = {'acmecorp.io/pool': 'gpu'}
        self.nodes = [FakeCluster.node(f'gpu-{r}', gpus=8, **labels, **{'acmecorp.io/rack': r})
                      for r in ('r1', 'r2', 'r3')]

    def run_with(self, placement=('gpu-r1', 'gpu-r2', 'gpu-r3') * 2, change=None):
        cluster = FakeCluster(self.data['site'], self.data['model-files'], self.nodes, placement)
        if change:
            change(cluster)
        with tempfile.TemporaryDirectory() as temp:
            token = Path(temp) / 'token'
            token.write_text('synthetic-token')
            report = run_smoke(Path(temp), 'r.json', self.data['site'], self.data['model-files'],
                               cluster, ('--auth-file', str(token)))
            self.assertNotIn('synthetic-token', json.dumps(report))
        return {c['name'] for c in report['checks'] if c['status'] == 'FAIL'}, report

    def test_healthy_fleet_passes_sixteen_checks(self):
        failed, report = self.run_with()
        self.assertEqual(failed, set())
        self.assertEqual(len(report['checks']), 16)

    def test_each_failure_is_caught_by_its_own_check(self):
        def service_public(c):
            next(o for o in c.objects if o['kind'] == 'Service')['spec']['type'] = 'LoadBalancer'

        def old_kubelet(c):
            c.nodes[0]['status']['nodeInfo']['kubeletVersion'] = 'v1.35.9+rke2r1'

        def no_auth(c):
            c.auth_enforced = False

        def open_policy(c):
            c.objects.append({'kind': 'NetworkPolicy', 'metadata': {'name': 'oops'},
                              'spec': {'podSelector': {}, 'ingress': [{}], 'policyTypes': ['Ingress']}})

        def wide_open_ports(c):
            policy = copy.deepcopy(next(o for o in c.objects if o['metadata']['name'] == 'sglang-gateway'))
            policy['metadata']['name'] = 'extra'
            policy['spec']['ingress'][0]['from'] = [{
                'namespaceSelector': {'matchExpressions': [{'key': 'x', 'operator': 'DoesNotExist'}]},
                'podSelector': {'matchExpressions': [{'key': 'x', 'operator': 'DoesNotExist'}]}}]
            c.objects.append(policy)

        def control_paths_open(c):
            c.proxied = False

        def scaled_down(c):
            deployment = next(o for o in c.objects if o['kind'] == 'Deployment')
            deployment['spec']['replicas'] = 3
            deployment['status'].update(updatedReplicas=3, availableReplicas=3)

        for change, expected in ((service_public, 'services-private'), (old_kubelet, 'kubernetes-version'),
                                 (no_auth, 'access-control'), (open_policy, 'network-policies'),
                                 (wide_open_ports, 'network-policies'), (scaled_down, 'deployment-current'),
                                 (control_paths_open, 'access-control')):
            with self.subTest(expected):
                self.nodes = copy.deepcopy(self.nodes)
                failed, _ = self.run_with(change=change)
                self.assertIn(expected, failed)
                self.nodes[0]['status']['nodeInfo']['kubeletVersion'] = 'v1.36.7+rke2r1'

    def test_lopsided_racks_fail(self):
        failed, _ = self.run_with(placement=('gpu-r1',) * 4 + ('gpu-r2', 'gpu-r3'))
        self.assertEqual(failed, {'rack-spread'})

    def test_shared_model_volume_must_be_multi_host(self):
        claim = {'status': {'phase': 'Bound', 'accessModes': ['ReadWriteOnce']}}
        self.assertTrue(smoke.volume_ok(claim, shared=False))
        self.assertFalse(smoke.volume_ok(claim, shared=True))


if __name__ == '__main__':
    unittest.main()
