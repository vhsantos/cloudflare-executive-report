# Installation and first report

From nothing to your first PDF in about 10 minutes.

## 1. Requirements

- Python **3.11 or newer** (`python3 --version`)
- Internet access to `api.cloudflare.com`
- A Cloudflare account with at least one zone (domain)

No system packages or compilers are needed: all dependencies install from prebuilt wheels.

## 2. Install the `cf-report` command

Pick **one** of these. `pipx` is recommended: it installs the tool in its own environment and puts
`cf-report` on your `PATH`, without touching your system Python.

```bash
# Option A (recommended): pipx
pipx install cloudflare-executive-report

# Option B: uv
uv tool install cloudflare-executive-report

# Option C: plain virtual environment
python3 -m venv ~/.venvs/cf-report
~/.venvs/cf-report/bin/pip install cloudflare-executive-report
# link it into ~/.local/bin, so it is on PATH and matches the scheduling examples
mkdir -p ~/.local/bin && ln -s ~/.venvs/cf-report/bin/cf-report ~/.local/bin/cf-report
```

Optional extras, added in brackets:

| Extra | Adds                                   | Install with                                      |
| ----- | -------------------------------------- | ------------------------------------------------- |
| `ai`  | AI-written summary ([AI guide](AI.md)) | `pipx install 'cloudflare-executive-report[ai]'`  |
| `svg` | SVG charts/maps (sharper, bigger PDFs) | `pipx install 'cloudflare-executive-report[svg]'` |

Check it works:

```bash
cf-report --help
```

## 3. Create a read-only Cloudflare API token

In the Cloudflare dashboard: **Manage Account → Account API Tokens → Create Token → Custom Token**,
and add these permissions, all as **Read**:

- **Required:** Zone › Zone, Zone › Analytics
- **Recommended:** Zone › DNS, Zone › SSL and Certificates, Zone › Zone Settings,
  Zone › Firewall Services, Zone › WAF
- **Optional:** Account › Access: Audit Logs, Account › Account Settings

Set **Zone Resources** to the domains you want in the report. Copy the token right away: Cloudflare
shows it only once. More detail on each permission: [SECURITY.md](../SECURITY.md).

## 4. Create the config file

```bash
cf-report init
```

Paste the token when asked (it is not shown while you type). This writes
`~/.cf-report/config.yaml` (permissions `600`). It starts with **no zones**, so do step 5 next.

> Prefer not to store the token in a file? Leave the prompt empty and export
> `CF_REPORT_API_TOKEN=...` instead (see [Secrets and precedence](USAGE.md#secrets-and-precedence)).

## 5. Add your zones

```bash
cf-report zones list                    # zones your token can see
cf-report zones add --all               # add all of them
# or one at a time:
cf-report zones add --name example.com
```

## 6. Check the token

```bash
cf-report validate
```

You want `0 MISSING` and `All required permissions are available.` If something is `MISSING`, edit
the token in Cloudflare and add that permission.

## 7. Generate your first report

```bash
cf-report report -o report.pdf --last 7
```

`report` downloads the data it needs, caches it, and writes the PDF. The first run takes longer:
it fetches every day once and downloads a small map dataset (~3 MB, cached in
`~/.local/share/cartopy`). Later runs only fetch new days.

Done. Open `report.pdf`.

## What's next

- Change the period: `--last-month`, `--last-week`, `--yesterday`, `--start/--end` ([USAGE](USAGE.md))
- Pick the depth: `--profile minimal | executive | detailed`
- Send it by email: fill the `email:` section of the config and add `--email` ([USAGE](USAGE.md#email))
- Run it every week or month automatically: [SCHEDULING.md](SCHEDULING.md)

## Where things live

| Path                       | What                                         |
| -------------------------- | -------------------------------------------- |
| `~/.cf-report/config.yaml` | Config (token, zones, PDF and email options) |
| `~/.cf-report/cache/`      | Cached Cloudflare data, one folder per zone  |
| `~/.cf-report/history/`    | Report snapshots (JSON) used for comparisons |
| `~/.local/share/cartopy/`  | Map data downloaded on the first report      |

## Upgrade and uninstall

```bash
pipx upgrade cloudflare-executive-report        # or: uv tool upgrade cloudflare-executive-report
pipx uninstall cloudflare-executive-report      # or: uv tool uninstall cloudflare-executive-report
rm -rf ~/.cf-report                             # also remove config, cache and history
```

## Troubleshooting

| Message                                          | Fix                                                              |
| ------------------------------------------------ | ---------------------------------------------------------------- |
| `cf-report: command not found`                   | Run `pipx ensurepath` and open a new terminal                    |
| `No zones configured`                            | Step 5: `cf-report zones add --all`                              |
| `Config already exists`                          | `init` never overwrites; edit `~/.cf-report/config.yaml` instead |
| `Authentication failed` / exit code 3            | Wrong or expired token, or missing permission: re-run step 6     |
| `Error: --output / -o is required.`              | `report` needs `-o file.pdf`                                     |
| Exit code 4 / "rate-limited"                     | Cloudflare throttled some days; run again later to fill them     |
| Exit code 5 / "Cache lock still held"            | Another `cf-report` is running on the same cache                 |
| `email.smtp_from or email.smtp_user is required` | Set `email.smtp_from` (the sender address) in the config         |
| `litellm not installed - AI summary unavailable` | Reinstall with the `[ai]` extra (see step 2)                     |

Add `-v` (or `-vv`) before the command for more detail, e.g. `cf-report -v report -o r.pdf --last 7`.
