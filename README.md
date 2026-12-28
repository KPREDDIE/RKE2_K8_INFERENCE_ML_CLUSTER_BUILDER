# RKE2 Inference Cluster Builder

Build files for running a private large language model on your own NVIDIA GPU servers.

You describe your site in a few JSON files. The kit checks them, then writes Kubernetes
manifests for you to review and deploy. **It never changes a server or cluster by itself.**

| Profile | What you get | Use it for |
|---|---|---|
| `demo` | 1 control-plane host, 1 GPU host, 1 model replica | A lab, learning, a proof of concept |
| `fleet` | 3 or 5 control-plane hosts, CPU hosts, up to 250 hosts in total, replicas spread across racks | A colocation cage, such as Equinix IBX |

> **Status.** The software versions are documented by their vendors to work together, and the
> manifests have been run on a real RKE2 cluster. **No physical server, GPU or real model has
> been tested.** See [what was and was not tested](VALIDATION.md).

## How it fits together

```mermaid
flowchart LR
  You[Site JSON files] --> Check[prepare.py checks inputs and versions]
  Check --> Files[Review bundle]
  Files -->|elemental.json| Rancher[Rancher management cluster]
  Rancher --> Hosts[Servers: OS and RKE2]
  Files -->|workload.json through Git and Argo CD| Model[SGLang on GPU hosts]
  Hosts --> Model
  Gateway[Your API gateway] -->|port 30002, API key| Model
  Prom[Prometheus] -->|port 30001, metrics only| Model
```

## Quick start

You need Python 3.12 or newer. Nothing else is required to generate and check files.

```bash
# 1. Make your own copy of the kit
python acmecorp-native-llm-inference-platform/scripts/scaffold.py --output my-cluster
cd my-cluster

# 2. See what information is missing (use config/fleet for the fleet profile)
python scripts/prepare.py --check --config-dir config

# 3. Fill in those fields, then write the files to review
python scripts/prepare.py --config-dir config --output generated/review-001
```

Step 2 is meant to fail at first: it lists every field you must fill in. The
[operator quick start](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/operator-quickstart.md)
explains each one.

> **Warning.** Applying `elemental.json` and booting the media it creates **erases the chosen
> disk** on every server that boots it. Follow Day 0 before doing either.

## Which document do I need?

| I want to... | Read |
|---|---|
| Fill in the configuration | [Operator quick start](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/operator-quickstart.md) |
| Plan racks, power and network in Equinix | [Equinix colocation guide](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/equinix-colo.md) |
| Install servers | [Day 0](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/day0-elemental.md) |
| Deploy the model and test it | [Day 1](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/day1-deploy-test.md) |
| Fix, upgrade, grow or recover it | [Day 2](acmecorp-native-llm-inference-platform/assets/build-kit/runbooks/day2-operations.md) |
| Answer an auditor | [Control map](acmecorp-native-llm-inference-platform/assets/build-kit/architecture/controls.md) |
| Know why these versions | [Versions](acmecorp-native-llm-inference-platform/assets/build-kit/architecture/releases.md) |
| Understand the design | [Architecture](acmecorp-native-llm-inference-platform/assets/build-kit/architecture/architecture.md) and [decisions](acmecorp-native-llm-inference-platform/assets/build-kit/architecture/decisions.md) |
| See test results | [Validation record](VALIDATION.md) |

## Versions

| Component | Version | Component | Version |
|---|---|---|---|
| RKE2 | v1.36.7+rke2r1 | SGLang | 0.5.23 |
| Rancher | v2.15.5 | Argo CD | v3.6.7 |
| Elemental operator | v1.9.2 | OpenTelemetry Collector | v0.167.0 |
| NVIDIA GPU Operator | v26.7.3 | Model | Qwen3.6-27B, pinned commit |

`python scripts/compat.py` (inside the kit) checks this set against vendor rules, and
`prepare.py` refuses to write files for a combination the vendors do not document.

## Working on this repository

```bash
python tools/build.py --check                       # unit tests, links, pins
python tools/build.py --output release/YYYY-MM-DD   # the same checks, then package
```

[tools/cluster_smoke](tools/cluster_smoke/README.md) runs the manifests on a disposable
cluster. The same offline checks run on every pull request.

```text
acmecorp-native-llm-inference-platform/
  SKILL.md                 instructions for AI assistants using this kit
  scripts/                 scaffold.py copies the kit; install.py installs the skill
  assets/build-kit/        the kit itself
    config/                your site: demo here, fleet/ for a colocation fleet
    scripts/               checks, renderers and the post-deployment smoke test
    platform/              GPU Operator values, namespaces, audit policy
    observability/         Prometheus, OpenTelemetry and alert rules
    architecture/          design, decisions, control map, versions
    runbooks/              Day 0, 1 and 2, Equinix, handoff
    versions/              pinned versions and vendor compatibility rules
tools/                     repository build, validation and cluster tests
validation/                saved test evidence
release/                   packaged kit and skill
```

## What this does not give you

- A production sign-off, a SOC report, or PCI or FIPS certification. See the
  [control map](acmecorp-native-llm-inference-platform/assets/build-kit/architecture/controls.md).
- A client-facing gateway with user login, quotas or per-tenant isolation.
- Model quality or safety testing, or measured performance.
