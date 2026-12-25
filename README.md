# auto-process-nanopore

Runs the [process-nanopore](https://github.com/BCCDC-PHL/process-nanopore) pipeline on Oxford Nanopore (GridION and PromethION) sequencing runs, after they've been uploaded.
The pipeline trims the reads, and combines them into a single fastq file for each sample.

It's a service that scans for new sequencing runs repeatedly, and analyzes them one at a time.

# Installation

```
conda create -n auto-process-nanopore -c conda-forge -c bioconda "python>=3.12" pip nextflow
conda activate auto-process-nanopore
pip install git+https://github.com/BCCDC-PHL/auto-process-nanopore@v0.2.0
```

These must also be on the `PATH`:

- `conda`, which nextflow uses to create the pipeline's environment
- [`dorado`](https://github.com/nanoporetech/dorado), which the pipeline uses to trim reads

The service logs where it found them, and the version of nextflow, when it starts (`programs_found`).

**Nextflow 26 or later:** `process-nanopore` v0.1.0 only works if `NXF_SYNTAX_PARSER=v1` is set in the environment. The [start script](systemd/start-auto-process-nanopore) sets it.

# Usage

```
auto-process-nanopore --config config.json
```

| Argument | Description |
|---|---|
| `-c`, `--config` | Path to the config file (required) |
| `--log-level` | `debug`, `info`, `warning` or `error` (default: `info`) |
| `--log-file` | Append logs to this file, rotated at midnight (default: log to stdout) |
| `--log-retention-days` | Number of rotated log files to keep (default: 90). `0` keeps all of them |
| `--once` | Run a single scan, then exit |

# Configuration

Start with [`config-template.json`](config-template.json). The config is reloaded before each scan and each sequencing run. If it becomes invalid, the last valid config is used.

| Key | Description |
|---|---|
| `run_parent_dirs` | Directories that contain sequencing run directories |
| `analysis_work_dir` | Directory for nextflow's temporary files |
| `conda_cache_dir` | Directory for the conda environments that nextflow creates |
| `pipelines` | The pipeline to run. There must be exactly one |
| `scan_interval_seconds` | Time to wait between scans (default: 3600) |
| `excluded_runs_list` | Path to a file with one sequencing run ID per line. These aren't analyzed (optional) |
| `notification` | Set `send_notification_emails` to `true` to send an email to `recipient_email_addresses` when an analysis completes. `system_config_file` is a JSON file with the `auth_url`, `client_id`, `client_secret`, `email_url` and `sender_email` for the email service (optional) |

# Which sequencing runs are analyzed

A sequencing run is analyzed if all of these are true. If one isn't being analyzed, use `--log-level debug` to see which of them wasn't met.

- Its directory name is a GridION or PromethION sequencing run ID, eg. `20261015_1336_X2_FBG78506_b2f5b6a3` or `20260828_1544_P2S_00020-A_PAU96455_44eda675`
- It has an `upload_complete.json` file
- We can write to its directory, and read `fastq_pass`
- It has no `fastq_pass_combined` directory
- It isn't in the `excluded_runs_list`

It must also have exactly one `sample_sheet*.csv` file, or an `analyze_run_failed` error is logged on each scan.

# Outputs

These are written to the sequencing run's directory:

| Path | Description |
|---|---|
| `fastq_pass_combined/` | The pipeline's output: `<SAMPLE_ID>_<BARCODE>_RL.fastq.gz` for each sample, and nextflow's log and reports |
| `combine_fastq_complete.json` | Written when the analysis is complete. [auto-fastq-symlink](https://github.com/BCCDC-PHL/auto-fastq-symlink) waits for this file |

## When an analysis fails

An `analysis_failed` error is logged, and `fastq_pass_combined/analysis_failed.json` is written. Both include the end of nextflow's output, and the path to the work directory, which is kept.
It isn't tried again automatically. **To try again, delete the `fastq_pass_combined` directory.**

If the service is stopped during an analysis, nextflow is stopped, the partial output is deleted, and the analysis is started again when the service is next started.
If it's killed (eg. by a power failure), the partial output is deleted at the next start instead. Only run one instance of the service for each directory of sequencing runs.

# Running as a service

[`systemd/auto-process-nanopore.service`](systemd/auto-process-nanopore.service) runs the tool as a systemd user service.
It uses [`systemd/start-auto-process-nanopore`](systemd/start-auto-process-nanopore) to activate the conda environment, because systemd doesn't load `~/.bashrc`.

Check the paths in both files, then install them:

```
mkdir -p ~/bin ~/.config/systemd/user ~/.config/auto-process-nanopore
cp systemd/start-auto-process-nanopore ~/bin/
cp systemd/auto-process-nanopore.service ~/.config/systemd/user/
```

Put the config at `~/.config/auto-process-nanopore/config.json`. Then start the service:

```
systemctl --user daemon-reload
systemctl --user enable auto-process-nanopore
systemctl --user restart auto-process-nanopore
```

Logs are written to `~/.local/state/auto-process-nanopore/logs/auto-process-nanopore.log.jsonl`, in [JSON Lines](https://jsonlines.org/) format.
If there's nothing there, run `~/bin/start-auto-process-nanopore` by hand to see the error.

For the service to run while the user isn't logged in, lingering must be enabled for the user (`loginctl enable-linger`).

If the service exits with an error, it's restarted after a minute. If it's started 5 times within an hour, systemd gives up, and it stays in the `failed` state.
Once you've fixed the problem, start it again:

```
systemctl --user reset-failed auto-process-nanopore
systemctl --user start auto-process-nanopore
```

Starting or restarting the service yourself counts towards the limit too. If systemd refuses to start it, use `reset-failed`.

# Tests

```
python -m unittest
```
