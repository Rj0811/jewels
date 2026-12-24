# JEWELS V3

This branch contains the independent JEWELS V3 research, market recording,
supervised paper simulation and read-only dashboard. It does not submit real
orders. Legacy implementations and simulation outputs are retained in Git
history, but are not needed to deploy V3.

## Quick start

From the repository root, with Python 3.12 recommended:

```sh
python3 v3/deployment.py install
cp -n v3/automation.example.json v3/automation.local.json
```

On Windows PowerShell use `py -3.12 v3/deployment.py install` and copy the
example only if the local config does not exist.

Review the local configuration and verify the venue contract tick size before
starting. All paths in the config are relative to the config file. Keep existing
recordings and use a separate journal for paper mode. The example enables
recording only; live execution is disabled.

Linux / macOS:

```sh
./.jewels-venv/bin/python v3/deployment.py check --config v3/automation.local.json
./.jewels-venv/bin/python v3/deployment.py start --config v3/automation.local.json
```

Windows PowerShell:

```powershell
.\.jewels-venv\Scripts\python.exe v3/deployment.py check --config v3/automation.local.json
.\.jewels-venv\Scripts\python.exe v3/deployment.py start --config v3/automation.local.json
```

The dashboard is served on loopback at http://127.0.0.1:8765. For a remote VM
use SSH local port forwarding, not a public dashboard port. Stop through the
deployment command (same reviewed configuration) or foreground Ctrl+C before
changing settings. See the [V3 guide](v3/README.md) for deployment, backup,
research and paper validation commands.

## Tests

```sh
python -m unittest discover -s v3 -p 'test_*.py'
python v3/deployment.py accept --out acceptance-001
```

Synthetic acceptance is not proof of real-feed completeness, trading
profitability, or a live execution qualification.
