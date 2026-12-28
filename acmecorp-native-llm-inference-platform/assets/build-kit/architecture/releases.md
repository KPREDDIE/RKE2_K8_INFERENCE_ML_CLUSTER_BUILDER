# Versions and why they were chosen

Checked **28 December 2026**. Pins are in [candidates.json](../versions/candidates.json); the
rules that say they work together are in [compatibility.json](../versions/compatibility.json).

## What was wrong before

The October 2026 pins were each project's newest release. Together they could not be deployed:

- **RKE2 1.37 was too new for Rancher 2.15**, which offers 1.34 to 1.36 and whose chart
  refuses to install on 1.37.
- **RKE2 1.37 was too new for Argo CD 3.5**, tested on 1.33 to 1.36.
- The GPU Operator values used `cdi.default`, which chart v26.7 no longer has.

## Current set

Every component below documents support for **Kubernetes 1.36**.

| Component | Was | Now | Supports Kubernetes | Source |
|---|---|---|---|---|
| RKE2 | v1.37.1 | **v1.36.7+rke2r1** | is 1.36 | [Release](https://github.com/rancher/rke2/releases/tag/v1.36.7%2Brke2r1) |
| Rancher | v2.15.2 | **v2.15.5** | 1.34 to 1.36 | [RKE2 versions Rancher offers](https://raw.githubusercontent.com/rancher/kontainer-driver-metadata/release-v2.15/channels-rke2.yaml) |
| Elemental operator | v1.9.2 | **v1.9.2** (chart 110.0.0) | needs Rancher 2.15 | [Chart index](https://github.com/rancher/charts/blob/release-v2.15/index.yaml) |
| GPU Operator | v26.7.1 | **v26.7.3** | 1.33 to 1.37 | [Platform support](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/platform-support.html) |
| Argo CD | v3.5.4 | **v3.6.7** | 1.34 to 1.37 | [Tested versions](https://github.com/argoproj/argo-cd/blob/v3.6.7/docs/operator-manual/tested-kubernetes-versions.md) |
| SGLang | 0.5.21 | **0.5.23** | any | [Release](https://github.com/sgl-project/sglang/releases/tag/v0.5.23) |
| OpenTelemetry Collector | v0.162.0 | **v0.167.0** | any | [Release](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/tag/v0.167.0) |
| Qwen3.6-27B | `6a9e13b` | unchanged | | [Model card](https://huggingface.co/Qwen/Qwen3.6-27B) |

**NVIDIA driver:** the SGLang image is built with CUDA 13.0.3, whose release notes ask for
driver [580.126.20 or newer](https://docs.nvidia.com/cuda/archive/13.0.3/cuda-toolkit-release-notes/index.html).
The driver lives in your host image.

### Why not the very newest?

- **RKE2 v1.36.8** exists, but Rancher 2.15 does not offer it yet.
- **RKE2 1.37 with Rancher 2.16** passes the check and is the natural next upgrade. Rancher
  2.16.0 is a first release; a bank fleet should wait for a patch or two.
- **SGLang 1.0** is a new major version with a newer CUDA. Test it on real GPUs first.

## Things that changed underneath

- **GPU metric names.** The metrics exporter in GPU Operator v26.7.3 renamed several series:
  `DCGM_FI_DEV_XID_ERRORS` is now `DCGM_FI_DEV_XID_ERROR`, and `DCGM_FI_DEV_GPU_TEMP` is now
  `DCGM_FI_DEV_GPU_TEMP_CELSIUS`. Old dashboards and alerts go silent, not red. Update them.
- **containerd 2** is required by GPU Operator v26.7. RKE2 1.36 includes it.
- **CIS benchmark.** RKE2 1.35 and newer map to
  [CIS v2.0](https://docs.rke2.io/security/hardening_guide); the setting is `profile: cis`.

## Still needs proof at your site

The version check cannot answer these. Record the answer in `compatibility_evidence`.

1. **SL Micro with the GPU Operator.** NVIDIA's partner table lists SUSE Linux Enterprise
   Server 15 and 16, **not SL Micro**. Get written confirmation from SUSE, or change the host OS.
2. **Rancher Prime.** Paid support has its own
   [support matrix](https://www.suse.com/suse-rancher/support-matrix/all-supported-versions/).
3. **Your exact server, GPU, NIC and firmware**, tested together.
4. **Image digests and model checksums** from your own registry and model mirror.

## How to update a version

1. Read the release notes and the vendor's supported-version page.
2. Edit `candidates.json`. If it is a new release line, add a rule **with its source** to
   `compatibility.json`. Lines that are not listed are refused on purpose.
3. Match the versions in `config/` and `config/fleet/`.
4. Run `python scripts/compat.py`, then `python tools/build.py --check` from the repository.
5. Run the [cluster smoke test](https://github.com/KPREDDIE/RKE2_K8_INFERENCE_ML_CLUSTER_BUILDER/blob/main/tools/cluster_smoke/README.md).
6. Upgrade one layer at a time: Rancher first, then RKE2, then add-ons.
