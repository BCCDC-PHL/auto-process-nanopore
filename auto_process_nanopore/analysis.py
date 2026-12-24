import datetime
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import threading

from enum import StrEnum
from pathlib import Path
from typing import Optional

from auto_process_nanopore.model import Config, Pipeline, Run

log = logging.getLogger(__name__)

OUTPUT_DIRNAME = 'fastq_pass_combined'

# Written to the top level of the run directory. auto-fastq-symlink waits for this file.
COMPLETE_FILENAME = 'combine_fastq_complete.json'

# Written to the output directory
IN_PROGRESS_FILENAME = 'analysis_in_progress.json'
FAILED_FILENAME = 'analysis_failed.json'

# How long nextflow has to cancel its jobs and exit, before it's killed.
PIPELINE_STOP_TIMEOUT_SECONDS = 120

# How often to check if the pipeline has finished.
POLL_INTERVAL_SECONDS = 1


class AnalysisStatus(StrEnum):
    not_started = "not_started"
    in_progress = "in_progress"
    # The service was killed while the pipeline was running
    interrupted = "interrupted"
    complete = "complete"
    failed = "failed"
    # There's an output directory, but nothing to say how it got there
    unknown = "unknown"


def write_json_atomic(path: Path, obj: object) -> None:
    """
    Write `obj` to `path` as JSON, via a temporary file that is renamed over
    `path`, so that readers never see a partially-written file.
    """
    tmp_path = f"{path}.tmp"
    with open(tmp_path, 'w') as f:
        json.dump(obj, f, indent=2)
        f.write('\n')
    os.replace(tmp_path, path)


def _process_exists(pid: Optional[int]) -> bool:
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # It exists, but belongs to another user.
        pass
    return True


def get_analysis_status(run_dir: Path) -> AnalysisStatus:
    """
    Determine the status of a run's analysis from the files in its run directory.

    :param run_dir: Path to the run directory.
    :return: The status.
    """
    outdir = run_dir / OUTPUT_DIRNAME
    if (run_dir / COMPLETE_FILENAME).exists():
        return AnalysisStatus.complete
    if not outdir.exists():
        return AnalysisStatus.not_started
    if (outdir / FAILED_FILENAME).exists():
        return AnalysisStatus.failed

    try:
        in_progress = json.loads((outdir / IN_PROGRESS_FILENAME).read_text())
    except (OSError, ValueError):
        return AnalysisStatus.unknown

    # We only run one pipeline at a time, so if this process started it, it isn't running any more.
    service_running = in_progress['pid'] != os.getpid() and _process_exists(in_progress['pid'])
    if in_progress['hostname'] != socket.gethostname() or service_running or _process_exists(in_progress['nextflow_pid']):
        return AnalysisStatus.in_progress

    return AnalysisStatus.interrupted


def clean_up_interrupted_analysis(run: Run) -> None:
    """
    Delete the output and work directories of an interrupted analysis, so that it can be started again.

    :param run: A sequencing run whose analysis status is `interrupted`.
    """
    outdir = run.path / OUTPUT_DIRNAME
    work_dir = json.loads((outdir / IN_PROGRESS_FILENAME).read_text())['work_dir']
    log.warning({
        "event_type": "interrupted_analysis_deleted",
        "sequencing_run_id": run.sequencing_run_id,
        "analysis_output_dir": str(outdir),
        "analysis_work_dir": work_dir,
    })
    shutil.rmtree(work_dir, ignore_errors=True)
    shutil.rmtree(outdir)


def build_pipeline_command(config: Config, pipeline: Pipeline, run: Run, work_dir: Path) -> list[str]:
    """
    Builds the pipeline command to be executed.

    :param config: The application config
    :param pipeline: The pipeline
    :param run: The sequencing run
    :param work_dir: Nextflow work directory
    :return: The pipeline command to be executed, as a list of strings
    """
    report_prefix = f"{run.path / OUTPUT_DIRNAME / run.sequencing_run_id}_{pipeline.short_name}"
    pipeline_command = [
        'nextflow',
        '-log', f"{report_prefix}_nextflow.log",
        'run',
        pipeline.name,
        '-r', pipeline.version,
        '-profile', 'conda',
        '--cache', config.conda_cache_dir,
        '-work-dir', work_dir,
        '-with-report', f"{report_prefix}_report.html",
        '-with-trace', f"{report_prefix}_trace.tsv",
        '-with-timeline', f"{report_prefix}_timeline.html",
    ]
    for flag, value in pipeline.parameters.items():
        pipeline_command += ['--' + flag]
        if value is not None:
            pipeline_command += [value]

    return list(map(str, pipeline_command))


def _stop_pipeline(process: subprocess.Popen) -> None:
    """
    Ask nextflow to stop, so that it can cancel its jobs. Kill it if it takes too long.
    """
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=PIPELINE_STOP_TIMEOUT_SECONDS)
    except ProcessLookupError:
        pass
    except subprocess.TimeoutExpired:
        log.warning({"event_type": "pipeline_stop_timed_out", "nextflow_pid": process.pid})
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _run_command(command: list[str], cwd: Path, output_path: Path, stop: threading.Event, on_start) -> Optional[int]:
    """
    Run a command, writing its output to a file.

    :return: Exit status, or None if it was stopped because a shutdown was requested.
    """
    with open(output_path, 'w') as output:
        # Run it in its own session, so that Ctrl-C is only sent to us, and we decide what to do.
        process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            on_start(process.pid)
            while process.poll() is None:
                if stop.wait(POLL_INTERVAL_SECONDS):
                    _stop_pipeline(process)
                    return None
        except BaseException:
            # Never leave the pipeline running without us (eg. after a second Ctrl-C).
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise

    # It may have been stopped by the same signal that we were.
    if process.returncode != 0 and stop.is_set():
        return None

    return process.returncode


def run_pipeline(config: Config, pipeline: Pipeline, run: Run, stop: threading.Event) -> AnalysisStatus:
    """
    Run a pipeline on a sequencing run that hasn't been analyzed yet.

    - If the pipeline completes, `combine_fastq_complete.json` is written to the run directory, and the work directory is deleted.
    - If it fails, `analysis_failed.json` is written to the output directory. The output and work directories are
      kept for debugging, and it isn't tried again until the output directory is deleted.
    - If a shutdown is requested, the pipeline is stopped, and the output and work directories are deleted, so that the
      analysis is started again after a restart.
    - If the pipeline can't be started at all, the directories are deleted and an exception is
      raised, so that it's tried again on the next scan.

    :param config: The app config
    :param pipeline: The pipeline
    :param run: The sequencing run
    :param stop: Event that is set when a shutdown has been requested.
    :return: Status of the analysis: complete, failed or interrupted
    """
    outdir = run.path / OUTPUT_DIRNAME
    timestamp = datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')
    work_dir = config.analysis_work_dir / f"work-{run.sequencing_run_id}_{pipeline.short_name}_{timestamp}"
    pipeline_command = build_pipeline_command(config, pipeline, run, work_dir)
    # Nextflow writes a description of what went wrong here, if it fails.
    nextflow_output_path = work_dir / 'nextflow_output.txt'
    event = {"sequencing_run_id": run.sequencing_run_id, "pipeline_command": pipeline_command}
    analysis_tracking = {"timestamp_analysis_start": datetime.datetime.now().isoformat()}

    def write_in_progress(nextflow_pid=None):
        write_json_atomic(outdir / IN_PROGRESS_FILENAME, {
            **analysis_tracking,
            "hostname": socket.gethostname(),
            "pid": os.getpid(),
            "nextflow_pid": nextflow_pid,
            "work_dir": str(work_dir),
        })

    def delete_dirs():
        shutil.rmtree(outdir, ignore_errors=True)
        shutil.rmtree(work_dir, ignore_errors=True)

    # If either of these already exists, it isn't ours to delete, so create them before the `try` block.
    os.makedirs(work_dir)
    try:
        os.mkdir(outdir)
    except OSError:
        os.rmdir(work_dir)
        raise

    try:
        write_in_progress()
        log.info({"event_type": "analysis_started", **event})
        returncode = _run_command(pipeline_command, work_dir, nextflow_output_path, stop, write_in_progress)
    except BaseException:
        delete_dirs()
        raise

    if returncode is None:
        delete_dirs()
        log.warning({"event_type": "analysis_interrupted", **event})
        return AnalysisStatus.interrupted

    if returncode != 0:
        nextflow_output = nextflow_output_path.read_text(errors='replace')[-5000:]
        details = {"exit_status": returncode, "analysis_work_dir": str(work_dir), "nextflow_output": nextflow_output}
        write_json_atomic(outdir / FAILED_FILENAME, {
            **analysis_tracking,
            "timestamp_analysis_failed": datetime.datetime.now().isoformat(),
            **details,
        })
        os.remove(outdir / IN_PROGRESS_FILENAME)
        log.error({"event_type": "analysis_failed", **event, "analysis_output_dir": str(outdir), **details})
        return AnalysisStatus.failed

    analysis_tracking["timestamp_analysis_complete"] = datetime.datetime.now().isoformat()
    analysis_tracking["pipeline_name"] = pipeline.name
    analysis_tracking["pipeline_version"] = pipeline.version
    write_json_atomic(run.path / COMPLETE_FILENAME, analysis_tracking)
    os.remove(outdir / IN_PROGRESS_FILENAME)
    shutil.rmtree(work_dir, ignore_errors=True)
    log.info({"event_type": "analysis_complete", **event})

    return AnalysisStatus.complete
