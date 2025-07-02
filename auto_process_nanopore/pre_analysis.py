import csv
import datetime
import glob
import json
import logging
import os
import shutil
import subprocess


def check_analysis_dependencies_complete(config, pipeline: dict[str, object], run):
    """
    Check that all of the entries in the pipeline's `dependencies` config have completed. If so, return True. Return False otherwise.

    Pipeline completion is determined by the presence of an `analysis_complete.json` file in the analysis output directory.

    :param config: The config dictionary
    :type config: dict
    :param pipeline:
    :type pipeline: dict[str, object]
    :param run: The run dictionary
    :type run: dict
    :return: Whether or not all of the pipelines listed in `dependencies` have completed.
    :rtype: bool
    """
    # This system currently only consists of one pipeline,
    # so it has no upstream pipeline dependencies.
    all_dependencies_complete = True

    return all_dependencies_complete


def pre_analysis_process_nanopore(config, pipeline, run):
    """
    Prepare the first analysis pipeline for execution.

    :param config: The config dictionary
    :type config: dict
    :param pipeline: The pipeline dictionary
    :type pipeline: dict
    :param run: The run dictionary
    :type run: dict
    :return: The prepared pipeline dictionary
    :rtype: dict
    """
    sequencing_run_id = run['sequencing_run_id']
    pipeline_short_name = pipeline['name'].split('/')[1]
    pipeline_minor_version = ''.join(pipeline['version'].rsplit('.', 1)[0])
    
    base_analysis_outdir = run['run_dir']
    pipeline_output_dirname = 'fastq_pass_combined'
    outdir = os.path.abspath(os.path.join(
        base_analysis_outdir,
        pipeline_output_dirname,
    ))
    
    pipeline['parameters']['run_dir'] = run['run_dir']
    pipeline['parameters']['samplesheet'] = run['samplesheet']
    pipeline['parameters']['outdir'] = outdir

    return pipeline


def prepare_analysis(config, pipeline, run):
    """
    Prepare the pipeline for execution.

    :param config: The config dictionary
    :type config: dict
    :param pipeline: The pipeline dictionary. Expected keys: ['name', 'version', 'parameters']
    :type pipeline: dict
    :param run: The run dictionary. Expected keys: ['sequencing_run_id', 'analysis_parameters']
    :type run: dict
    :return: The prepared pipeline dictionary
    :rtype: dict
    """
    sequencing_run_id = run['sequencing_run_id']

    pipeline_name = pipeline['name']
    pipeline_short_name = pipeline_name.split('/')[1]
    pipeline_minor_version = ''.join(pipeline['version'].rsplit('.', 1)[0])
    pipeline_output_dirname = '-'.join([pipeline_short_name, pipeline_minor_version, 'output'])

    base_analysis_work_dir = config['analysis_work_dir']
    analysis_timestamp = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    work_dir = os.path.abspath(os.path.join(base_analysis_work_dir, 'work-' + sequencing_run_id + '_' + pipeline_short_name + '_' + analysis_timestamp))
    pipeline['parameters']['work_dir'] = work_dir

    run_analysis_outdir = run['run_dir']
    pipeline_output_dir = os.path.abspath(os.path.join(run_analysis_outdir, 'fastq_pass_combined'))
    pipeline['parameters']['outdir'] = pipeline_output_dir

    report_path = os.path.abspath(os.path.join(pipeline_output_dir, sequencing_run_id + '_' + pipeline_short_name + '_report.html'))
    pipeline['parameters']['report_path'] = report_path

    trace_path = os.path.abspath(os.path.join(pipeline_output_dir, sequencing_run_id + '_' + pipeline_short_name + '_trace.tsv'))
    pipeline['parameters']['trace_path'] = trace_path

    timeline_path = os.path.abspath(os.path.join(pipeline_output_dir, sequencing_run_id + '_' + pipeline_short_name + '_timeline.html'))
    pipeline['parameters']['timeline_path'] = timeline_path

    log_path = os.path.abspath(os.path.join(pipeline_output_dir, sequencing_run_id + '_' + pipeline_short_name + '_nextflow.log'))
    pipeline['parameters']['log_path'] = log_path

    analysis_dependencies_complete = check_analysis_dependencies_complete(pipeline, run, run_analysis_outdir)
    if not analysis_dependencies_complete:
        logging.info(json.dumps({"event_type": "analysis_dependencies_incomplete", "pipeline_name": pipeline_name, "sequencing_run_id": sequencing_run_id}))
        return None

    if pipeline_name == 'BCCDC-PHL/process-nanopore':
        return pre_analysis_process_nanopore(config, pipeline, run)
    else:
        logging.error(json.dumps({
            "event_type": "pipeline_not_supported",
            "pipeline_name": pipeline_name,
            "sequencing_run_id": sequencing_run_id
        }))
        return None
