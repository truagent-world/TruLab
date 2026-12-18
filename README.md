# TruLab

**Core runtime kernel, CLI, and local web server for [TruAgent](https://github.com/truagent-world).**

Part of [TruAgent](https://github.com/truagent-world) · [Website](https://truagent-world.github.io/) · [Handbook](https://github.com/truagent-world/Handbook) · [Roadmap & Paper](https://github.com/truagent-world#roadmap)

TruLab compiles `schema_version: "3.0"` **Scenario** and **Case** packages into deterministic Core IR, isolates each **Run** inside its own sandboxed SQLite database, controlled files, workspaces, and optional Python `WorldHandler`, and records aligned chat logs, execution traces, and token usage (`usage.json`).

## Install & Check

The core kernel uses the **Python 3.9+ standard library only** (zero third-party Python dependencies). Offline validation and reporting work out of the box. Live runs also require Git, the local Raft service (`./raftdev start trulab`, port `13051`), an agent runtime (`pi`, `dsh`, or a custom `command`), and sandbox authorization (`--session-admin` requires Python 3.11+). See [Environment Setup](https://github.com/truagent-world/Handbook/blob/main/guide/00-setup.md) for full steps.

```bash
./setup.sh                            # Create .venv, install trulab, and check readiness
source .venv/bin/activate
trulab --help                         # Or: python3 -m trulab --help
python3 tools/check_env.py --strict   # Verify live-run dependencies
```

> **Companion repos**: Place [Scenarios](https://github.com/truagent-world/Scenarios) and [Frontend](https://github.com/truagent-world/Frontend) beside `TruLab` (`../Scenarios`, `../Frontend`), or set `TRULAB_SCENARIOS_DIR` / `TRULAB_FRONTEND_DIR`. Scenarios must live outside the `TruLab` directory.

## Web Server (with Frontend)

```bash
# Full local run mode (temporary admin grant; password is never saved)
python3 -m trulab.web --session-admin --port 8766

# Preview-only mode (no admin grant needed)
python3 -m trulab.web --port 8766
```

Open `http://localhost:8766/` for the homepage, `http://localhost:8766/quick-start.html` for the 5-step builder, or `http://localhost:8766/handbook.html` for the offline Handbook. Add `--allow-custom-handler` only after reviewing a scenario's Python `WorldHandler`.

## CLI Mode

```bash
trulab guide                          # Built-in CLI help
trulab scenario list                  # Browse Scenarios in ../Scenarios

# Launch a controlled non-interactive Run
trulab run OLSampledRun --scenario openlibrary_sampled \
  --non-interactive --idle-timeout 30 --duration 600

# Inspect canonical Run artifacts
trulab runs show OLSampledRun
trulab runs chat OLSampledRun
trulab runs trace OLSampledRun
trulab report OLSampledRun
trulab view OLSampledRun --port 8771  # Optional: requires sibling Frontend
```

## Handbook

- [Environment Setup](https://github.com/truagent-world/Handbook/blob/main/guide/00-setup.md) · [Web Quickstart](https://github.com/truagent-world/Handbook/blob/main/guide/01-web-quickstart.md) · [CLI Quickstart](https://github.com/truagent-world/Handbook/blob/main/guide/01-quickstart.md)
- [Custom Code & Extensions](https://github.com/truagent-world/Handbook/blob/main/guide/02-custom-code.md) · [Troubleshooting](https://github.com/truagent-world/Handbook/blob/main/guide/03-troubleshooting.md)
- [Kernel Design](https://github.com/truagent-world/Handbook/blob/main/concepts/02-kernel-design.md) · [Scenario Contract](https://github.com/truagent-world/Handbook/blob/main/reference/scenario-contract.md) · [Token Usage](https://github.com/truagent-world/Handbook/blob/main/reference/usage.md)
