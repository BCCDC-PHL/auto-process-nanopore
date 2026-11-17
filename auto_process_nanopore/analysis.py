import datetime
import json
import logging
import os
import shutil
import subprocess


log = logging.getLogger(__name__)

from auto_process_nanopore.model import Config, CustomJSONEncoder, Pipeline, Run


def build_pipeline_command(config: Config, pipeline: Pipeline) -> list[str]:
    """
    Builds the pipeline command to be executed.

    :param config: The application config
    :param pipeline: The pipeline dictionary
    :param params: Pipeline parameters
    :return: The pipeline command to be executed, as a list of strings
    :rtype: list
    """

    pipeline_command = [
        'nextflow',
        '-log', pipeline.parameters['log_path'],
        'run',
        pipeline.name,
        '-r', pipeline.version,
        '-profile', 'conda',
        '--cache', config.conda_cache_dir,
        '-work-dir', pipeline.parameters['work_dir'],
        '-with-report', pipeline.parameters['report_path'],
        '-with-trace', pipeline.parameters['trace_path'],
        '-with-timeline', pipeline.parameters['timeline_path'],
    ]
    pipeline.parameters.pop('log_path', None)
    work_dir = pipeline.parameters.pop('work_dir', None)
    pipeline.parameters.pop('report_path', None)
    pipeline.parameters.pop('trace_path', None)
    pipeline.parameters.pop('timeline_path', None)

    for flag, value in pipeline.parameters.items():
        if value is None:
            pipeline_command += ['--' + flag]
        else:
            pipeline_command += ['--' + flag, value]

    pipeline.parameters['work_dir'] = work_dir
    
    return pipeline_command


def run_pipeline(config: Config, pipeline: Pipeline, run: Run):
    """
    Run a pipeline.

    :param config: The app config
    :param pipeline: The pipeline
    :param run: The sequencing run 
    :return: None
    :rtype: None
    """

    analysis_tracking = {
        "timestamp_analysis_start": datetime.datetime.now().isoformat()
    }
    pipeline_command = build_pipeline_command(config, pipeline)
    pipeline_command_str = list(map(str, pipeline_command))

    analysis_work_dir = pipeline.parameters['work_dir']
    analysis_result = None
    try:
        os.makedirs(analysis_work_dir)
        log.info({
            "event_type": "analysis_started",
            "sequencing_run_id": run.sequencing_run_id,
            "pipeline_command": pipeline_command_str
        })
        analysis_result = subprocess.run(
            pipeline_command_str,
            capture_output=True,
            check=True,
            cwd=analysis_work_dir
        )
        if analysis_result.returncode == 0:
            analysis_tracking["timestamp_analysis_complete"] = datetime.datetime.now().isoformat()
            analysis_complete_path = os.path.join(run.path, 'combine_fastq_complete.json')
            with open(analysis_complete_path, 'w') as f:
                json.dump(analysis_tracking, f, indent=2)
                f.write('\n')
            log.info({
                "event_type": "analysis_complete",
                "sequencing_run_id": run.sequencing_run_id,
                "pipeline_command": pipeline_command_str,
            })
        else:
            log.error({
                "event_type": "analysis_failed",
                "sequencing_run_id": run.sequencing_run_id,
                "pipeline_command": pipeline_command_str
            })
        return analysis_result
    except subprocess.CalledProcessError as e:
        log.error({
            "event_type": "analysis_failed",
            "sequencing_run_id": run.sequencing_run_id,
            "pipeline_command": pipeline_command_str
        })
