# Cluster smoke test

Deploys the rendered manifests to a throwaway Kubernetes cluster and checks 21 behaviours.
Unit tests check what we write; this checks what Kubernetes does with it.

> **Use a disposable cluster only.** The test deletes and creates namespaces, changes node
> labels and GPU counts, and writes `/var/lib/acmecorp-smoke-model` on this machine.

## What is real and what is not

| Real | Simulated |
|---|---|
| Kubernetes API, admission and scheduler | GPUs (a number patched onto the node) |
| RKE2 with the CIS profile, Canal network policy, etcd encryption, audit log | SGLang (a stub that takes the same flags and applies the same key rules) |
| Rancher and Elemental resource definitions | Rancher and Elemental controllers (not running) |
| Pods, probes and checksum verifier on one host | Model weights (three tiny files) |
| The operator's own `smoke.py` | All other fleet hosts ([kwok](https://kwok.sigs.k8s.io/)) |

## The tests

| Tier | Tests | Proves |
|---|---|---|
| `api` | 7 | Every object is accepted under strict checking; typos and privileged pods are refused |
| `node` | 6 | The model server starts, answers and is isolated; a changed model never starts |
| `fleet` | 6 | Clients reach only the filtered API port; replicas spread over racks, grow from 24 to 64, and survive losing a rack |
| `rke2` | 2 | The audit log records access without values; secrets are encrypted on disk |

## Run it

`api` needs only an API server with the vendor resource definitions installed, and is the default. The rest need
a single-node RKE2 cluster on this Linux machine, run as root.

1. Install the resource definitions from the pinned releases: Elemental operator
   `config/crd/bases/`, Rancher `pkg/crds/yaml/generated/provisioning.cattle.io_clusters.yaml`,
   and Prometheus Operator `prometheusrules`.
2. Build and import the stub image:

   ```bash
   python tools/cluster_smoke/build_stub_image.py --output /tmp/stub.tar   # prints IMAGE
   ctr -a /run/k3s/containerd/containerd.sock -n k8s.io images import /tmp/stub.tar
   ```

3. For `fleet`, start kwok with its `stage-fast.yaml`, after adding
   `imageID: {{ .image | Quote }}` under each container status, and
   `--manage-nodes-with-annotation-selector=kwok.x-k8s.io/node=fake`.
4. Run:

   ```bash
   python tools/cluster_smoke/run.py --context default --disposable \
     --tiers api,node,fleet,rke2 --node NODE_NAME --image IMAGE --output evidence/cluster.json
   ```

For the `rke2` tier, start RKE2 with `profile: cis` and the kit's `platform/audit-policy.yaml`.
