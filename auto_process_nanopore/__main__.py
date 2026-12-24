#!/usr/bin/env python

import argparse
import datetime
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading

import auto_process_nanopore.core as core

from auto_process_nanopore.config import load_config
from auto_process_nanopore.logging_config import configure_logging
from auto_process_nanopore.model import Config

log = logging.getLogger(__name__)


def install_signal_handlers() -> threading.Event:
    """
    Request a graceful shutdown on SIGINT (Ctrl-C) or SIGTERM.

    The first signal sets the returned event. It's checked between
    sequencing runs, and while sleeping between scans. If a pipeline is running, it's stopped and
    its partial outputs are removed, so that the analysis is started again
    after a restart (see `analysis.run_pipeline`). A second signal stops the process
    immediately, without waiting for the pipeline to stop cleanly.

    :return: Event that is set when a shutdown has been requested.
    :rtype: threading.Event
    """
    stop = threading.Event()

    # Python runs signal handlers in the main thread, in between whatever else it's doing. It may be
    # writing a log entry or holding the lock in `stop`, so logging or setting `stop` in a handler could fail or
    # deadlock. If it's just about to wait, the handler may not run until it's finished waiting.
    # So we have the signal number written to a pipe as soon as it arrives, and act on it in another thread.
    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    signal.set_wakeup_fd(write_fd)

    def wait_for_signal():
        signum = os.read(read_fd, 1)[0]
        try:
            log.info({"event_type": "shutdown_requested", "signal": signal.Signals(signum).name})
        finally:
            stop.set()

    threading.Thread(target=wait_for_signal, daemon=True).start()

    def restore_default_handlers(signum, frame):
        # Raises KeyboardInterrupt
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, signal.default_int_handler)

    signal.signal(signal.SIGINT, restore_default_handlers)
    signal.signal(signal.SIGTERM, restore_default_handlers)

    return stop


def check_programs() -> bool:
    """
    Log where the programs that we need were found, since that depends on how the service is started.

    :return: Whether nextflow is available. We can't do anything without it.
    """
    # dorado is used by the pipeline. It may be available where the jobs run, even if it isn't here.
    paths = {name: shutil.which(name) for name in ['nextflow', 'conda', 'dorado']}
    for name, path in paths.items():
        if path is None:
            log.warning({"event_type": "program_not_found", "program": name, "PATH": os.environ.get('PATH')})
    if paths['nextflow'] is None:
        log.critical({"event_type": "startup_failed", "reason": "nextflow not found"})
        return False

    version = None
    try:
        result = subprocess.run(['nextflow', '-version'], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        version = next((line.strip() for line in result.stdout.splitlines() if 'version' in line), None)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning({"event_type": "nextflow_version_check_failed", "error": str(e)})
    log.info({"event_type": "programs_found", **paths, "nextflow_version": version})

    return True


def reload_config(config_path: os.PathLike, current_config: Config) -> Config:
    """
    Reload the config file, so that changes take effect without restarting.
    If the config can't be loaded, continue with the last valid config.

    :param config_path: Path to the config file.
    :param current_config: The last valid config.
    :return: The reloaded config, or the current config if reloading failed.
    """
    try:
        return load_config(config_path)
    except Exception:
        log.exception({"event_type": "load_config_failed", "config_file": os.path.abspath(config_path)})
        return current_config


def run_scan(config_path: os.PathLike, config: Config, stop: threading.Event) -> Config:
    """
    Run one complete scan, and analyze each sequencing run that's ready.

    :param config_path: Path to the config file, reloaded before each sequencing run.
    :param config: Application config.
    :param stop: Event that is set when a shutdown has been requested.
    :return: The most recently loaded config.
    """
    scan_start_timestamp = datetime.datetime.now()

    for run in core.scan(config):
        if stop.is_set():
            break
        config = reload_config(config_path, config)
        try:
            core.analyze_run(config, run, stop)
        # A problem with one run shouldn't stop other runs from being analyzed. It will be retried on the next scan.
        except OSError as e:
            # Expected, environmental problems (missing files, permissions, network storage).
            # The message says what went wrong, so a traceback wouldn't add anything.
            log.error({
                "event_type": "analyze_run_failed",
                "sequencing_run_id": run.sequencing_run_id,
                "error_type": type(e).__name__,
                "error": str(e),
            })
        except Exception:
            log.exception({"event_type": "analyze_run_failed", "sequencing_run_id": run.sequencing_run_id})

    if stop.is_set():
        log.info({"event_type": "scan_interrupted"})
    else:
        scan_duration_seconds = (datetime.datetime.now() - scan_start_timestamp).total_seconds()
        log.info({"event_type": "scan_complete", "scan_duration_seconds": scan_duration_seconds})

    return config


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('-c', '--config', required=True)
    parser.add_argument('--log-level', default="info", choices=['debug', 'info', 'warning', 'error'])
    parser.add_argument('--log-file', help='Append logs to this file, rotated daily at midnight (default: log to stdout)')
    parser.add_argument('--log-retention-days', type=int, default=90, help='Number of rotated log files to keep. 0 keeps all of them (default: 90)')
    parser.add_argument('--once', action='store_true', help='Run a single scan, then exit')
    args = parser.parse_args()

    configure_logging(args.log_level, args.log_file, args.log_retention_days)
    log.debug({"event_type": "debug_logging_enabled"})

    # Fail fast if the config is invalid at startup.
    try:
        config = load_config(args.config)
    except Exception:
        log.critical({"event_type": "load_config_failed", "config_file": os.path.abspath(args.config)}, exc_info=True)
        return 1
    log.info({"event_type": "config_loaded", "config_file": os.path.abspath(args.config)})

    if not check_programs():
        return 1

    stop = install_signal_handlers()

    try:
        while True:
            config = run_scan(args.config, config, stop)
            # Returns early (True) if a shutdown is requested while we're waiting.
            if args.once or stop.wait(config.scan_interval_seconds):
                break
            config = reload_config(args.config, config)
    except KeyboardInterrupt:
        # A second signal, after a shutdown was already requested.
        log.warning({"event_type": "shutdown_forced"})
        return 130

    log.info({"event_type": "shutdown_complete"})

    return 0


if __name__ == '__main__':
    sys.exit(main())
