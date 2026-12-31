# Scheduling reports (cron and systemd timers)

Run `cf-report` automatically, for example a weekly report every Monday and a monthly report on the
1st, optionally sent by email.

## Why you need a daily sync

Cloudflare only keeps analytics for a limited time (Free plan: 7 days for DNS and security, 30 days
for HTTP; see *Data retention* in the [README](../README.md)). A monthly
report run on the 1st asks for days that are already gone, and gets an almost empty PDF.

So schedule **two** things:

1. a **daily sync** that saves yesterday's data to the local cache while Cloudflare still has it
   (cached days are kept even after Cloudflare drops them);
2. the **reports** (weekly, monthly...), which then read from that cache.

The daily sync below uses `--last 3`, so a missed day (machine off, rate limit) is picked up on the
next run. Days already cached are skipped, so it costs only a few API calls.

## Before you schedule anything

1. Finish the [installation guide](INSTALL.md) and generate one report by hand. The first run fills
   the cache and downloads the map data, so scheduled runs start fast.
2. Find the full path of the command; schedulers don't use your shell's `PATH`:

   ```bash
   command -v cf-report      # e.g. /home/you/.local/bin/cf-report
   ```

3. Run `cf-report validate`. Besides the token, it warns when `--email` or the AI summary would
   fail (missing sender, litellm not installed, no AI key).
4. If you use `--email`, test it once by hand:
   `cf-report report -o test.pdf --last 7 --email`.

Good to know:

- **All dates are UTC.** `--last-week` is the previous Monday–Sunday, `--last-month` the previous
  calendar month. Schedule runs at least an hour after midnight UTC so the last day is complete.
- **Overlapping runs are safe.** A second run waits up to 30 seconds for the cache lock, then exits
  with code 5.
- **Exit codes:** `0` OK, `4` Cloudflare rate-limited some days (PDF written without them, email
  **not** sent; the next run fills the gap), anything else is an error.

## Token for scheduled runs

The token in `~/.cf-report/config.yaml` works as-is. To keep it out of the config file, put it in an
environment file instead:

```bash
install -m 600 /dev/null ~/.cf-report/env
echo 'CF_REPORT_API_TOKEN=your-token-here' >> ~/.cf-report/env
```

Both examples below can read that file. SMTP settings can be passed the same way
(`CF_REPORT_SMTP_PASSWORD`, ...; see [USAGE](USAGE.md#secrets-and-precedence)).

## Example files

Ready-to-use files for both options are in [`examples/scheduling/`](../examples/scheduling/):

| File                                   | What it does                                            |
| -------------------------------------- | ------------------------------------------------------- |
| `cf-report-sync.service` / `.timer`    | Daily cache sync, 01:15 UTC                             |
| `cf-report-weekly.service` / `.timer`  | Weekly report (`--last-week --email`), Monday 06:00 UTC |
| `cf-report-monthly.service` / `.timer` | Monthly report (`--last-month --email`), 1st 06:30 UTC  |
| `crontab.example`                      | The same jobs for cron                                  |

They expect `cf-report` at `~/.local/bin/cf-report` and write PDFs to `~/reports`. That path is
where it lands with:

- `pipx install` or `uv tool install` (default location);
- `pip install --user`;
- a virtual environment linked as shown in [INSTALL.md](INSTALL.md#2-install-the-cf-report-command).

Installed elsewhere (for example system-wide in `/usr/local/bin`)? Change the path in each file to
the output of `command -v cf-report`. Drop `--email` if you only want the PDF.

## Option A: systemd user timers (recommended on Linux)

Timers catch up on runs missed while the machine was off and log to the journal.

Download the files (or, from a clone of this repo,
`cp examples/scheduling/cf-report-* ~/.config/systemd/user/`):

```bash
mkdir -p ~/.config/systemd/user
cd ~/.config/systemd/user
for f in sync weekly monthly; do
  curl -fsSLO https://raw.githubusercontent.com/vhsantos/cloudflare-executive-report/master/examples/scheduling/cf-report-$f.service
  curl -fsSLO https://raw.githubusercontent.com/vhsantos/cloudflare-executive-report/master/examples/scheduling/cf-report-$f.timer
done
```

Enable them (always keep the sync timer; skip the reports you don't need):

```bash
systemctl --user daemon-reload
systemctl --user enable --now cf-report-sync.timer cf-report-weekly.timer cf-report-monthly.timer
loginctl enable-linger "$USER"     # keep user timers running when you are logged out
```

For reference, this is the weekly service:

```ini
[Service]
Type=oneshot
EnvironmentFile=-%h/.cf-report/env
ExecStartPre=/usr/bin/mkdir -p %h/reports
ExecStart=/bin/sh -c 'exec "$HOME/.local/bin/cf-report" report -o "$HOME/reports/weekly-$(date -u +%%F).pdf" --last-week --email'
```

`%h` is your home directory and `%%` a literal `%`.

Runs log at the `log_level` from your config, so warnings (a failed AI model, missing days) show in
the journal. Set `log_level: warning` in `config.yaml` for shorter logs.

Useful commands:

```bash
systemctl --user list-timers 'cf-report*'          # next run times
systemctl --user start cf-report-weekly.service    # run it now
journalctl --user -u cf-report-weekly.service      # logs of past runs
```

## Option B: cron

Download [`crontab.example`](https://raw.githubusercontent.com/vhsantos/cloudflare-executive-report/master/examples/scheduling/crontab.example), replace `/home/you/.local/bin/cf-report` with
your path from `command -v cf-report`, then paste the lines you want into `crontab -e`:

```cron
15 1 * * * /home/you/.local/bin/cf-report sync --last 3 >> "$HOME/.cf-report/cron.log" 2>&1
0 6 * * 1  /home/you/.local/bin/cf-report report -o "$HOME/reports/weekly-$(date -u +\%F).pdf" --last-week --email >> "$HOME/.cf-report/cron.log" 2>&1
```

- Create the output folder once: `mkdir -p ~/reports`.
- `%` must be written as `\%` inside a crontab line.
- Using the env file instead of a token in the config? Prefix the command with
  `set -a; . "$HOME/.cf-report/env"; set +a;`.
- Cron uses the server's local time. If the server is not on UTC, pick a time that is at least
  01:00 UTC.

## Keep the cache small (optional)

The cache grows by one folder per zone per day. To prune it, run a cleanup now and then (the last
line of `crontab.example` does it monthly):

```bash
cf-report clean --cache --older-than 400
```

Keep more days than the longest period you report on (for example 400 if you run `--last-year`).
