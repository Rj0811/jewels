# Secure Oracle Cloud deployment (Ubuntu 24.04)

This deployment is private by design. The Python app binds to loopback only; Tailscale
Serve provides private HTTPS access to authenticated devices in your tailnet. Do not
use Tailscale Funnel, do not open TCP 3000 to the internet, and do not expose the
development server directly on the Oracle public IP.

## Current scope and important limitation

This deploys the dashboard, analysis API and local paper ledger as a hardened service.
The current paper-trading update is triggered by the browser dashboard's candle-fetch
and analysis activity. Keep the XAUUSD 1m dashboard open on a connected client for
paper updates. The current branch does not yet contain a headless server-side market
data collector, so a browser closing or losing its connection stops new ledger updates.
The Linux service itself can remain running. Do not describe this version as fully
unattended trade collection.

No Delta private API keys are required. No broker order route exists in this feature.
The ML filter remains disabled. The assumed 0.63-point spread is not a measured quote.

## 1. Prepare the Oracle VM

1. Confirm the instance is Ubuntu 24.04 and SSH works using your own SSH key.
2. In the Oracle VCN security list / NSG, keep inbound TCP 22 restricted to your
   trusted source IP where practical. Remove public ingress rules for 3000, 8000,
   8080, 80 and 443 unless another independently secured service needs them.
3. Do not paste private keys, passwords, API tokens, or the public IP into GitHub or
   this chat. Do not upload an SSH private key.
4. Connect with SSH and verify:
   `lsb_release -a`, `free -h`, `df -h`, `timedatectl`.

## 2. Clone the feature branch

The repository is private. Use your own GitHub SSH authentication or a repository
read-only deploy key. Do not put a personal access token in the clone URL or shell
history.

```bash
sudo apt update
sudo apt install -y git
sudo git clone --branch xauusd-paper-trading-integration --single-branch \
  git@github.com:Rj0811/jewels.git /opt/jewels
```

If GitHub SSH authentication is not configured on the VM, configure a read-only
deploy key in GitHub repository Settings → Deploy keys. Keep the private key on the
VM with restrictive permissions; add only its public half to GitHub.

## 3. Install the hardened service

```bash
cd /opt/jewels
sudo bash deploy/install-ubuntu-24.04.sh
sudo systemctl start jewels
sudo systemctl status jewels --no-pager
curl --fail http://127.0.0.1:3000/api/health
```

The installer creates a non-login `jewels` user, a Python virtual environment,
a root-owned source tree, a systemd service with filesystem and privilege
restrictions, a persistent data directory at `/var/lib/jewels`, UFW defaults
(SSH allowed, other inbound traffic denied), Fail2ban and unattended security
upgrades. Check the firewall rules before ending your SSH session.

Configuration is in root-owned `/etc/jewels/jewels.env`. It should contain only:
`JEWELS_HOST=127.0.0.1`, `JEWELS_PORT=3000` and
`JEWELS_PAPER_LEDGER=/var/lib/jewels/xauusd_trades.json`. Never set the host to
`0.0.0.0`.

## 4. Install Tailscale and enable private HTTPS

Install Tailscale using its official Ubuntu instructions:
https://tailscale.com/download/linux/ubuntu

Authenticate this VM into your own tailnet:
```bash
sudo tailscale up
tailscale status
```

Enable MagicDNS and HTTPS certificates in the Tailscale admin console if prompted.
Then publish the local app privately to the tailnet:
```bash
sudo tailscale serve --bg 3000
sudo tailscale serve status
```

Open the HTTPS `.ts.net` URL printed by Tailscale from another device that is signed
into the same tailnet. Tailscale Serve is tailnet-only; its access follows your
Tailscale ACLs. Never substitute `tailscale funnel`. See
https://tailscale.com/docs/reference/tailscale-cli/serve and
https://tailscale.com/docs/features/tailscale-serve.

## 5. Verify

```bash
sudo systemctl is-enabled jewels
sudo systemctl is-active jewels
sudo ss -lntp | grep ':3000'
sudo ufw status verbose
sudo fail2ban-client status
curl --fail http://127.0.0.1:3000/api/health
sudo tailscale serve status
```

The port listing must show `127.0.0.1:3000`, not `0.0.0.0:3000` or
`[::]:3000`. From a device outside your tailnet, the HTTPS dashboard must not load.
Do not test by opening the Oracle public IP on port 3000.

Open the Tailscale HTTPS URL, select XAUUSD and 1m, and keep the browser connected
while paper collection is active. Check the status panel and CSV export. The first
observed completed 1m bar initializes the forward-only ledger; old chart history is
not backfilled.

## 6. Operations

- Logs: `sudo journalctl -u jewels -f`
- Restart: `sudo systemctl restart jewels`
- Stop: `sudo systemctl stop jewels`
- Health: `curl http://127.0.0.1:3000/api/health`
- Ledger: `sudo -u jewels cat /var/lib/jewels/xauusd_trades.json`
- Backup: copy `/var/lib/jewels/xauusd_trades.json` to encrypted storage outside
  the VM; do not commit it to Git.
- Updates: review a commit on the feature branch, pull it during a maintenance
  window, reinstall dependencies if requirements change, then restart the service.

## 7. Security notes

- The app no longer emits wildcard CORS headers; browser requests should be same-origin.
- The HTTP proxy accepts only HTTPS GET requests to explicitly approved Delta public
  API hosts and /v2 paths, rejects redirects, and caps upstream response size.
- The app is loopback-only by default and Tailscale Serve is the only recommended
  browser access path.
- UFW allows SSH only for inbound host firewall traffic. Also review Oracle VCN
  security lists / NSGs; both layers must agree.
- Keep Ubuntu packages patched. Keep SSH key-only where possible; do not disable
  password authentication until you have verified a second SSH session works.
- This is not a public multi-user application. Tailscale access should be restricted
  to your own trusted devices/users.
- The server still has no application-level user login. Its safety depends on loopback
  binding and the private Tailscale access boundary. Do not expose it by another proxy.
- The paper ledger is local and persistent; it is not committed to GitHub.
