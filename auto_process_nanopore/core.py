import copy
import logging
import os
import threading

from pathlib import Path
from typing import Iterator

import auto_process_nanopore.analysis as analysis
import auto_process_nanopore.instrument as instrument
import auto_process_nanopore.pre_analysis as pre_analysis

from auto_process_nanopore.analysis import AnalysisStatus
from auto_process_nanopore.model import Config, InstrumentType, Run
from auto_process_nanopore.notification import send_notification_email

log = logging.getLogger(__name__)


def is_accessible(run_dir: Path) -> bool:
    """
    Check whether we can read the files in the run directory, and write our output there.
    Newly-uploaded runs are only accessible by the uploading user until permissions are updated.

    :param run_dir: Path to the run directory.
    :return: True if the run directory is readable and writable, and the fastq files can be listed.
    """
    return os.access(run_dir, os.R_OK | os.W_OK | os.X_OK) and os.access(run_dir / 'fastq_pass', os.R_OK | os.X_OK)


def find_run_dirs(config: Config):
    """
    Find sequencing run directories under the 'run_parent_dirs' listed in the config
    that are ready to be analyzed.

    :param config: Application config.
    :return: Runs that are ready to be analyzed
    """
    for run_parent_dir in config.run_parent_dirs:
        subdirs = []
        try:
            subdirs = list(os.scandir(run_parent_dir))
        except OSError as e:
            # Parent dirs may be on network storage that's temporarily unavailable.
            # Skip it for this scan, and try again on the next one.
            log.error({
                "event_type": "failed_to_scan_run_parent_dir",
                "run_parent_dir": str(run_parent_dir),
                "error": str(e)
            })
            continue

        for subdir in subdirs:
            run_id = subdir.name
            run_dir = Path(subdir.path).resolve()
            instrument_type = instrument.determine_instrument_type(run_id)

            analysis_status = analysis.get_analysis_status(run_dir)

            conditions_checked = {
                "is_directory": subdir.is_dir(),
                "supported_run_id_format": instrument_type != InstrumentType.unknown,
                "upload_complete": (run_dir / 'upload_complete.json').exists(),
                "accessible": is_accessible(run_dir),
                "analysis_not_already_started": analysis_status in (AnalysisStatus.not_started, AnalysisStatus.interrupted),
                "not_excluded": run_id not in config.excluded_runs
            }

            if all(conditions_checked.values()):
                log.info({
                    "event_type": "run_directory_found",
                    "sequencing_run_id": run_id,
                    "run_directory_path": str(run_dir),
                })
                log.debug({
                    "event_type": "run_directory_checked",
                    "run_directory_path": str(run_dir),
                    "conditions_checked": conditions_checked
                })
                run = Run(
                    sequencing_run_id=run_id,
                    path=run_dir,
                    instrument_type=instrument_type,
                )
                yield run
            else:
                log.debug({
                    "event_type": "run_directory_skipped",
                    "run_directory_path": str(run_dir),
                    "conditions_checked": conditions_checked,
                    "analysis_status": analysis_status,
                })

def scan(config: Config) -> Iterator[Run]:
    """
    Scanning involves looking for all existing runs.

    :param config: Application config.
    :return: A run directory to analyze
    """
    log.info({"event_type": "scan_start"})
    yield from find_run_dirs(config)


def analyze_run(config: Config, run: Run, stop: threading.Event) -> None:
    """
    Run the pipeline on one sequencing run.

    :param config: Application config.
    :param run: Sequencing run
    :param stop: Event that is set when a shutdown has been requested.
    """
    if analysis.get_analysis_status(run.path) == AnalysisStatus.interrupted:
        analysis.clean_up_interrupted_analysis(run)

    # The config is used for other runs too, so don't modify it.
    pipeline = copy.deepcopy(config.pipelines[0])
    pre_analysis.prepare_analysis(pipeline, run)
    status = analysis.run_pipeline(config, pipeline, run, stop)

    if status == AnalysisStatus.complete and config.notification.get('send_notification_emails', False):
        try:
            send_notification_email(run, config.notification)
            log.info({"event_type": "notification_email_sent", "sequencing_run_id": run.sequencing_run_id})
        except Exception:
            # The analysis is still complete, so there's nothing to retry.
            log.exception({"event_type": "send_notification_email_failed", "sequencing_run_id": run.sequencing_run_id})
