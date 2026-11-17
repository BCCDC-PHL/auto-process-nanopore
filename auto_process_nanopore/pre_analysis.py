from _typeshed import Incomplete
import csv
import datetime
import glob
from io import UnsupportedOperation
import json
import logging
import os
import shutil
import subprocess

import auto_process_nanopore.samplesheet as samplesheet
from auto_process_nanopore.model import Config, CustomJSONEncoder, Run, Pipeline

log = logging.getLogger(__name__)

def check_analysis_dependencies_complete(config: Config, pipeline: Pipeline, run: Run) -> bool:
    """
    Check that all of the entries in the pipeline's `dependencies` config have completed. If so, return True. Return False otherwise.

    Pipeline completion is determined by the presence of an `analysis_complete.json` file in the analysis output directory.
    """
    # This system currently only consists of one pipeline,
    # so it has no upstream pipeline dependencies.
    all_dependencies_complete = True

    return all_dependencies_complete


def pre_analysis_process_nanopore(config: Config, pipeline: Pipeline, run: Run):
    """
    Prepare the analysis pipeline for execution.
    """
    base_analysis_outdir = run.path
    pipeline_output_dirname = 'fastq_pass_combined'
    outdir = os.path.abspath(os.path.join(
        base_analysis_outdir,
        pipeline_output_dirname,
    ))
    samplesheet_path = samplesheet.find_samplesheet(run)
    pipeline.parameters['run_dir'] = run.path
    pipeline.parameters['samplesheet'] = os.path.abspath(samplesheet_path)
    pipeline.parameters['outdir'] = outdir

    return pipeline


def prepare_analysis(config: Config, pipeline: Pipeline, run: Run):
    """
    Prepare the pipeline for execution.
    """
    sequencing_run_id = run.sequencing_run_id

    pipeline_name = pipeline.name
    pipeline_short_name = pipeline_name.split('/')[1]

    base_analysis_work_dir = config.analysis_work_dir
    analysis_timestamp = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    work_dir = os.path.abspath(os.path.join(base_analysis_work_dir, 'work-' + sequencing_run_id + '_' + pipeline_short_name + '_' + analysis_timestamp))
    pipeline.parameters['work_dir'] = work_dir

    run_analysis_outdir = run.path
    pipeline_output_dir = os.path.abspath(os.path.join(run_analysis_outdir, 'fastq_pass_combined'))
    pipeline.parameters['outdir'] = pipeline_output_dir

    report_path = os.path.abspath(os.path.join(pipeline_output_dir, run.sequencing_run_id + '_' + pipeline_short_name + '_report.html'))
    pipeline.parameters['report_path'] = report_path

    trace_path = os.path.abspath(os.path.join(pipeline_output_dir, run.sequencing_run_id + '_' + pipeline_short_name + '_trace.tsv'))
    pipeline.parameters['trace_path'] = trace_path

    timeline_path = os.path.abspath(os.path.join(pipeline_output_dir, run.sequencing_run_id + '_' + pipeline_short_name + '_timeline.html'))
    pipeline.parameters['timeline_path'] = timeline_path

    log_path = os.path.abspath(os.path.join(pipeline_output_dir, run.sequencing_run_id + '_' + pipeline_short_name + '_nextflow.log'))
    pipeline.parameters['log_path'] = log_path

    analysis_dependencies_complete = check_analysis_dependencies_complete(config, pipeline, run)
    if not analysis_dependencies_complete:
        log.info({
            "event_type": "analysis_dependencies_incomplete",
            "pipeline_name": pipeline_name,
            "sequencing_run_id": sequencing_run_id
        })
        raise FileNotFoundError(f"Dependencies not met for pipeline {pipeline_name} on run {sequencing_run_id}")

    if pipeline_name == 'BCCDC-PHL/process-nanopore':
        return pre_analysis_process_nanopore(config, pipeline, run)
    else:
        log.error({
            "event_type": "pipeline_not_supported",
            "pipeline_name": pipeline_name,
            "sequencing_run_id": sequencing_run_id
        })
        raise UnsupportedOperation(f"Pipeline: {pipeline_name} not supported on run {sequencing_run_id}")
