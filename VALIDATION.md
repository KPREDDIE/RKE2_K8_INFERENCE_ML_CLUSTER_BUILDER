# Validation record

## 28 December 2026

**In short:** everything that can be tested without GPU hardware was tested, including on a
real RKE2 cluster. Nothing has been tested on a physical server, a GPU or a real model.

| Check | Result | How |
|---|---|---|
| Unit tests | **48 of 48 pass** | `python tools/validate.py` |
| Version compatibility | Pass; the October pins are rejected | `scripts/compat.py` and its tests |
| Cluster smoke test | **21 of 21 pass** | RKE2 v1.36.7+rke2r1, evidence below |
| Operator smoke test (`smoke.py`) | 13 of 13 demo, 16 of 16 fleet | Run inside the cluster smoke test |
| OpenTelemetry config | Valid | `otelcol-contrib` v0.167.0 `validate` |
| Prometheus scrape config and 7 alert rules | Valid | `promtool` v3.17.0 |
| Independent review | 24 findings from two reviewers | All fixed except as listed below |

Evidence: [cluster-smoke-2026-12-28.json](validation/cluster-smoke-2026-12-28.json).
Method and limits: [tools/cluster_smoke](tools/cluster_smoke/README.md).

### The 21 cluster smoke tests

| # | Test | What it showed |
|---|---|---|
| 1-4 | Demo and fleet manifests | API server and Rancher/Elemental definitions accept all 48 objects |
| 5 | Platform files | Namespaces and alert rules accepted |
| 6-7 | Negative controls | A misspelled field and a privileged pod are both refused |
| 8 | Demo rollout | Model verified, containers Ready |
| 9 | Operator smoke, demo | 13 of 13 |
| 10-11 | Network isolation | Strangers blocked; the scraper reaches metrics only |
| 12 | No egress | The inference namespace cannot call out; a control pod can |
| 13 | Tampered model | Verifier fails, server never starts |
| 14 | Fleet rollout | 24 replicas, 8 per rack |
| 15 | Operator smoke, fleet | 16 of 16, with API key, through the client port |
| 16 | Gateway access | Reaches port 30002, not SGLang's port 30000 |
| 17 | Metrics discovery | All 24 replicas discoverable; one disruption allowed |
| 18 | Growth | 64 replicas on 12 GPU hosts plus the real one: 22, 21, 21 |
| 19 | Rack loss | All 64 recovered on two racks |
| 20 | Audit log | Secret access recorded, secret value absent |
| 21 | Encryption at rest | Secret unreadable in etcd files; a control value is readable |

### What was simulated

GPUs were numbers patched onto nodes. SGLang was a stub that accepts the same flags and
follows the same key rules. Model weights were three tiny files. All fleet hosts except one
were simulated, so rack-loss timing here says nothing about real recovery time. RKE2 ran in a
sandbox with two local changes unrelated to this kit: cgroup v1 allowed, and restricted OOM
scores. Rancher and Elemental controllers did not run; only their definitions checked the files.

### Not tested: do these before relying on it

1. Real servers: firmware, OS image, NVIDIA driver, GPU Operator, disk selection.
2. The real SGLang image as a non-root user with a read-only filesystem, and the real model.
3. Rancher building a cluster from `elemental.json`, including the Pod Security template,
   WireGuard, the drain settings and off-site etcd snapshots.
4. Speed, including streaming through the API sidecar; reload time; capacity limits.
5. etcd restore, host replacement, power-feed and switch failover.
6. Security testing and model quality.

### Review findings accepted, not fixed

- Total CPU and memory per host are not checked, because the kit does not know your host size.
  Eight replicas need eight times `cpu` and `memory`; the defaults need 64 CPUs and 768 GiB.

## Historical: 9 October 2026

Scope: local build and loopback HTTP tests; no management or workload cluster contacted.
Windows PowerShell; Python 3.13.5 for cached vendor schemas and bundled Python for the
standard-library build checks. Localhost tests require permission to connect to loopback.

| Check | Result |
|---|---|
| Regression suite | 21 PASS |
| Stale model revision with healthy old rollout | Rejected |
| Monitoring ingress policy | Only metrics port 30001 permitted |
| Proxy path guard | Non-metrics paths rejected without upstream request |
| Real HTTP worker | JSON and SSE loopback requests PASS |
| Trickling stream | Hard deadline terminates active request |
| Missing site inputs and Kubernetes-minor mismatch | Fail closed |
| Bundle, scaffold and installer overwrite protection | PASS |
| Generated standalone kit suite | PASS |
| Candidate/default version and model consistency | PASS |
| Python/JSON syntax and skill Markdown links | PASS |
| Cached Kubernetes/Elemental schemas | 12 objects PASS |

Build command: `python tools/build.py --output release/NEW_RELEASE`.
The buildspec enforces validation before packaging. Archive CHECKSUMS.txt verifies transport
integrity, not publisher authenticity. Runtime/media digests and real model hashes remain
site inputs. The old versioned archives are preserved.

The three review findings and residual live checks are recorded in README.md. No live GPU,
network isolation, Rancher admission, recovery or production acceptance has been established.
The schema library emits its existing RefResolver deprecation warning; validation succeeds.

## Historical: 5 October 2026


Date: 2026-10-05 (America/Phoenix). Environment: Windows PowerShell, Python 3.13.5.
Scope: local artifact behavior and offline schemas, not a deployed environment.

| Check | Result |
|---|---|
| Skill-creator quick_validate.py | PASS |
| Build-kit unittest suite | 13 tests PASS |
| Generated standalone kit runs its own suite | PASS |
| Scaffold and installer preserve existing destination | PASS |
| Unresolved Elemental/workload input refuses render and writes no output | PASS |
| Python syntax and JSON parsing | PASS |
| Local Markdown links inside the skill | PASS |
| Kubernetes v1.37.1 OpenAPI checks | 6 rendered objects PASS |
| Elemental operator v1.9.2 CRD schema checks | 6 rendered objects PASS |
| Source ZIP / skill archive CRC and member checksums | PASS |
| Extracted source ZIP reproducible rebuild | PASS |

The 13 tests cover unsafe/unresolved renders, model identity/path/hash validation, restricted
network/workload invariants, disjoint Elemental role selectors, empty-node false positives,
TLS/redirect policy, exact canary completion, a fully mocked successful smoke run, failed
cluster/HTTP handling without raw error leakage, and strict runtime inventory with preserved usages.
Mocks are synthetic; none of these tests establishes real inference or physical-host readiness.

## How the October checks were reproduced

The `--schemas` option described here was removed on 28 December 2026; the cluster smoke test
replaces it. Run `python tools/validate.py`. The standard suite requires no network or Python dependencies.
For the optional schema pass, use `python tools/validate.py --schemas PATH`, with PyYAML 6.0.2
and jsonschema 4.23.0 (versions used here). Place these publicly sourced files in PATH:

- kubernetes-v1.37.1.json from https://raw.githubusercontent.com/kubernetes/kubernetes/v1.37.1/api/openapi-spec/swagger.json
- machineregistrations.yaml from https://raw.githubusercontent.com/rancher/elemental-operator/v1.9.2/config/crd/bases/elemental.cattle.io_machineregistrations.yaml
- seedimages.yaml from https://raw.githubusercontent.com/rancher/elemental-operator/v1.9.2/config/crd/bases/elemental.cattle.io_seedimages.yaml
- machineinventoryselectortemplates.yaml from https://raw.githubusercontent.com/rancher/elemental-operator/v1.9.2/config/crd/bases/elemental.cattle.io_machineinventoryselectortemplates.yaml

Schemas are not included in the release. Kubernetes OpenAPI v2's int-or-string format is normalized
to its JSON union for validation. The library emits a RefResolver deprecation warning; this does
not affect the validation result. Vendor schema checks do not validate every unknown field,
Rancher admission behavior, policies, runtime compatibility or platform support.

Schema content SHA-256:
- `kubernetes-v1.37.1.json`: `465276aedf437726de5a6ed23a41b86d78bb0d347edf251a755ae26a93cdd8a6`
- `machineinventoryselectortemplates.yaml`: `59877588c77919fa3285e5e397c92a1eca2ca3179885e290916faac742ebbb20`
- `machineregistrations.yaml`: `ca0b75b86c3d20d8b14ddc654989c83762b7d7b2aa480907e6361bcc1f27aab9`
- `seedimages.yaml`: `bde73ffe576ad8b604c694add54c08b0ecf3613efd3d5724b9e60ea3dda0d6c6`

## Live checks not performed in October

Rancher Cluster CRD/admission server dry-run; management restore and inventory enrollment;
actual OS/kernel/firmware/driver/GPU compatibility; vendor stable-chart resolution and signatures;
SGLang image security/non-root startup; model artifact provenance and file hashes; PVC readiness;
CUDA/CDI and GPU memory; non-streaming/streaming inference; network/RBAC negative tests;
Prometheus/DCGM/OTel deployment and privacy; quality/safety; latency/throughput; worker rebuild;
etcd restore; rollback and independent human acceptance.

The candidate pins therefore remain unapproved integration inputs. Null site values are deliberate
release gates, not placeholder evidence. No live cloud, cluster, BMC, PXE or model endpoint was changed.
