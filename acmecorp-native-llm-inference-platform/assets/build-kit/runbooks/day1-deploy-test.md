# Day 1 — GPU, model, serving and validation

This guide does not include installation commands for Argo CD, Prometheus or the GPU Operator;
use your platform team's chart procedure with the values files named below. Replace CONTEXT
with the workload cluster's kubectl context.

**Owner:** Platform/LLMOps engineer. **Entry:** Day 0 exit and authorized workload context.
**Exit:** live acceptance evidence attached to release; failed checks remain visible.

## GPU and GitOps bootstrap

Confirm nodes Ready and their actual labels/resources. GPU Operator requires cluster-scoped
CRDs, RBAC and privileged host access in its own protected namespace. Restricted Pod Security
for inference does not apply unchanged to this operator namespace; document the scoped exception.
Mirror/pin its chart and every rendered image. Use platform/gpu-operator.values.yaml as values
for the v26.7.3 chart, not as an apply-able Kubernetes object. Render with Helm and
server-dry-run before adoption. Apply `platform/namespaces.yaml` first: under the CIS
profile, RKE2 rejects privileged pods in namespaces that are not labelled for them. Install
the Prometheus Operator before the GPU Operator, which creates a ServiceMonitor. The RKE2 containerd socket is /run/k3s/containerd/containerd.sock.
Use CDI; validate across a worker reboot. Toolkit changes can restart RKE2, so expect lab outage.

Bootstrap Argo CD with a reviewed immutable install artifact under the normal bootstrap identity.
It then owns the GPU/add-on/inference resources. Fleet and RKE2 HelmChart must not own the same
objects. For a one-time manual demo apply, explicitly record temporary bootstrap ownership and
adopt the exact manifests into Argo before ongoing changes. Do not use helm upgrade in parallel.
Record desired Git commit, Argo Synced/Healthy and observed image IDs; those are separate facts.

## Stage the model

Obtain the pinned Qwen snapshot in a controlled download/mirror environment. Validate provenance,
license, safetensors, tokenizer/config and any custom code. Materialize a clean read-only directory
with every file in config/model-files.json. Derive hashes from verified upstream/mirrored artifacts,
then independently compare the served copy. Never bless unknown local files by hashing them and
calling that provenance. Keep the master snapshot in durable private storage.

```bash
python scripts/verify_model.py --root MODEL_DIRECTORY --inventory config/model-files.json
```

Create/bind an existing acmecorp-model PVC in acmecorp-inference using the approved storage
provisioner. A local PV requires kubernetes.io/hostname affinity to the same site.json GPU node,
Retain reclaim policy and correct UID/GID 10001 read permissions. Keep model storage distinct
from Elemental's install disk and partition lifecycle. This kit does not fabricate a CSI provider.
Ensure the namespace exists through the same bootstrap owner before creating its PVC.

In a fleet, many hosts mount this volume at once, so it must be `ReadOnlyMany`; a local
volume will not work.

## Create the API keys

Fleet profile only. Create two different random keys in the inference namespace, through your
approved secret manager, in a Secret named by `api_key_secret` with the entries `api-key`
(for the gateway) and `admin-api-key` (for operators). Without them, SGLang lets any caller
replace model weights. The pod does not start until the Secret exists.

Label the gateway pods `acmecorp.inference-client=true` and send them to port **30002**. The
network policy admits no other pods and no other port. Port 30002 passes only `/v1/models`,
`/v1/completions`, `/v1/chat/completions` and `/metrics`. This matters: SGLang's own
`/server_info` page shows the admin key to anyone holding the ordinary key.

## Render and review serving

Set runtime_image to the verified digest; inspect the image's exact SGLang/CUDA version and
non-root startup. Use the approved review bundle, not a
fresh render: `prepare.py` is what checks versions and capacity.

```bash
(cd generated/review-001 && sha256sum -c CHECKSUMS.txt)
kubectl --context CONTEXT apply --dry-run=server -f generated/review-001/workload.json
kubectl --context CONTEXT diff -f generated/review-001/workload.json
```

After the approved GitOps synchronization (or recorded bootstrap apply), use:

```bash
kubectl --context CONTEXT get nodes
kubectl --context CONTEXT -n acmecorp-inference get pvc,pods,services,networkpolicies
kubectl --context CONTEXT -n acmecorp-inference rollout status deployment/sglang --timeout=2700s
```

The verifier hashes the full model before loading. Forty-five minutes is a startup allowance, not
an SLO; measure actual storage and startup time. The demo Recreate strategy needs no spare GPU
but has downtime. Do not add a PDB promising availability that one replica cannot provide.

## Smoke and additional acceptance

Open a private tunnel in one terminal, then run the test in another:

```bash
kubectl --context CONTEXT -n acmecorp-inference port-forward --address 127.0.0.1 service/sglang 30000:30000
```

```bash
python scripts/smoke.py --context CONTEXT --site config/site.json --endpoint http://127.0.0.1:30000 --output evidence/smoke-001.json
```

For a fleet, forward port 30002 instead (`30002:30002`, endpoint `http://127.0.0.1:30002`): that is
the port clients use. Use the fleet `site.json` and add `--inventory config/model-files.json` and
`--auth-file KEYFILE`, and `--minimum-nodes` with your total host count (17 for the template) so
that a host which never joined is noticed. Delete the key file afterwards.

| Checks | Names |
|---|---|
| Platform | nodes-ready, kubernetes-version, gpu-node-capacity |
| Security | namespace-restricted, network-policies, services-private |
| Right release running | model-volume-bound, serving-pods-and-digest, deployment-current |
| Service works | model-discovery, completion-canary, streaming-canary, sglang-metrics |
| Fleet only | rack-spread, disruption-budget, access-control |

It needs read access to nodes, the namespace, and in it pods, services, deployments,
persistentvolumeclaims, networkpolicies and poddisruptionbudgets, plus `pods/portforward`
create. It never reads secrets or changes the cluster. The tunnel reaches one replica, so a
pass shows the release is right, not that every replica answers; the metrics and
InferenceReplicasMissing alert cover the rest.

| Suite | Procedure and pass condition | Evidence |
|---|---|---|
| Static | Offline tests; pinned references; rendered schema; secret and image scans | Tool versions/results and manifest hashes |
| Host/GPU | Supported tuple; nvidia-smi, driver and memory inventory; CDI CUDA test after reboot | Sanitized hardware report and runtime image IDs |
| Inference | Supplied smoke all PASS; separate model quality/safety synthetic cases | smoke JSON; approved evaluation scores |
| Network | Unlabeled client denied; approved scrape to 30001 permitted and inference to 30000 denied from that scraper; no public service; model pod egress denied | Authorized negative-test report |
| Telemetry | SGLang/DCGM series visible; no content-bearing labels; no raw body logging | Scrape/label audit with synthetic leak canary |
| Performance | Cold/warm startup and requests; p50/p95 TTFT, ITL, throughput, queueing and HBM | Workload/version/concurrency and distributions |
| Recovery | Prior model/runtime/config rollback; worker rebuild; management restore isolated | Timed restore/rollback record |

Negative tests, CUDA jobs, drain/restart and load generation mutate or consume resources and
must be executed under the lab test change, not hidden inside smoke. Define SLO targets before
measurement; no synthetic example numbers count as results. OTel traces/enterprise gateway,
OIDC denial, per-tenant quotas and cache isolation are extension tests, not passes for this demo.

## Telemetry configuration extensions

Apply the starter alerts, configure Alertmanager, and send yourself a test alert. The
`release` label in the file must match your Prometheus Helm release name.

```bash
kubectl --context CONTEXT apply -f observability/alerts.yaml
```

Choose direct Prometheus scraping or the metrics-only OTel collector config. Both require
approved digest-pinned deployment/chart manifests in observability with the matching
acmecorp.metrics-client=true pod label. Adjust namespace/service names if site.json changed.
The values/config files are not standalone deployments. Capture real metric names before making
dashboard queries or alert thresholds. GPU Operator supplies DCGM; verify its ServiceMonitor or
scrape integration explicitly. Keep Grafana private and secrets external. No Honeycomb egress
or fabricated dashboard metrics are enabled here.
