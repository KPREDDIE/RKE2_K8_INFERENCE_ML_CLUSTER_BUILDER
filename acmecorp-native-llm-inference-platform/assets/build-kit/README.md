# Build kit

This folder is self-contained. Copy it, fill in `config/`, and generate files to review.
Nothing here contacts a cluster except `scripts/smoke.py`, which only reads the cluster and
sends a few test prompts.

## Order of work

1. [Operator quick start](runbooks/operator-quickstart.md): fill in the configuration.
2. [Equinix colocation guide](runbooks/equinix-colo.md): fleet profile only.
3. [Day 0](runbooks/day0-elemental.md): install servers and create the cluster.
4. [Day 1](runbooks/day1-deploy-test.md): deploy the model and test it.
5. [Day 2](runbooks/day2-operations.md): operate, upgrade and recover.
6. [Operations handoff](runbooks/operations-handoff.md): sign-off.

## Commands

| Command | What it does |
|---|---|
| `python scripts/prepare.py --check` | Lists every missing or invalid input |
| `python scripts/prepare.py --output DIR` | Writes the review bundle to a new folder |
| `python scripts/compat.py` | Checks that the pinned versions work together |
| `python scripts/verify_model.py --root DIR --inventory FILE` | Checks model files against approved checksums |
| `python scripts/smoke.py --help` | Tests a deployed service |
| `python scripts/runtime_inventory.py --help` | Lists the images really running |
| `python -m unittest discover -s tests` | Runs the offline tests |

Add `--config-dir config/fleet` to `prepare.py` for the fleet profile. Scripts need Python
3.12 or newer and no packages. `smoke.py` also needs `kubectl`.

## Rules the kit enforces

- **Missing information stops the build.** `null` means "you must supply this". Never invent a
  value to get past it.
- **Existing output is never overwritten.** Use a new folder name for each review.
- **Misspelled settings are errors**, so a typo cannot silently disable a protection.
- **Images are named by digest, models by checksum.** Tags can change after review; these cannot.
- **Undocumented version combinations are refused.**

## Requirements for the SGLang image

Use the `linux/amd64` image digest, not a multi-architecture index, so the smoke test can
compare it directly. The image must run as user 10001 with a read-only root filesystem and a
writable `/tmp`. If the vendor image does not, build a reviewed image that does. Do not relax
the security settings.
