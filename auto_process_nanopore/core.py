import datetime
import json
import glob
import logging
import os
import re
import shutil
import subprocess
import uuid

from typing import Iterator, Optional

import auto_process_nanopore.pre_analysis as pre_analysis
import auto_process_nanopore.analysis as analysis
import auto_process_nanopore.post_analysis as post_analysis

from auto_process_nanopore.notification import send_notification_email


def find_samplesheet(run_dir):
    """
    Find sample_sheet.csv file within a run dir. Returns None if no samplesheet found or
    if multiple samplesheets are found.
    """
    samplesheet_path = None
    samplesheet_glob = os.path.join(run_dir, 'sample_sheet*.csv')
    samplesheets = glob.glob(samplesheet_glob)
    if len(samplesheets) == 0:
        logging.error(json.dumps({'event_type': 'failed_to_find_samplesheet', 'samplesheet_glob': samplesheet_glob}))
        return None
    elif len(samplesheets) == 1:
        samplesheet_path =  samplesheets[0]
    elif len(samplesheets) > 1:
        logging.error(json.dumps({'event_type': 'found_multiple_samplesheets', 'samplesheet_glob': samplesheet_glob}))
        return None

    return samplesheet_path


def find_run_dirs(config, check_upload_complete=True):
    """
    Find sequencing run directories under the 'run_parent_dirs' listed in the config.

    :param config: Application config.
    :type config: dict[str, object]
    :param check_upload_complete: Check for presence of 'upload_complete.json' file.
    :type check_upload_complete: bool
    :param check_qc_check_complete: Check for presence of 'qc_check_complete.json' file.
    :type check_qc_check_complete: bool
    :return: Run directory. Keys: ['sequencing_run_id', 'run_dir', 'instrument_type']
    :rtype: Iterator[Optional[dict[str, str]]]
    """
    gridion_run_id_regex = "\\d{8}_\\d{4}_X\\d_[A-Z0-9]{8}_[a-f0-9]{8}"
    promethion_run_id_regex = "\\d{8}_\\d{4}_P2S_\\d{5}-[A-Z0-9]_[A-Z0-9]{8}_[a-f0-9]{8}"
    run_parent_dirs = config['run_parent_dirs']

    for run_parent_dir in run_parent_dirs:
        subdirs = os.scandir(run_parent_dir)

        for subdir in subdirs:
            run_id = subdir.name
            matches_gridion_regex = re.match(gridion_run_id_regex, run_id)
            matches_promethion_regex = re.match(promethion_run_id_regex, run_id)
            instrument_type = 'unknown'
            if matches_gridion_regex:
                instrument_type = 'gridion'
            elif matches_promethion_regex:
                instrument_type = 'promethion'
            upload_complete = os.path.exists(os.path.join(subdir, 'upload_complete.json'))
            combine_fastq_outdir = os.path.join(subdir, 'fastq_pass_combined')
            analysis_not_already_initiated = not os.path.exists(combine_fastq_outdir)
            not_excluded = True
            if 'excluded_runs' in config:
                not_excluded = not run_id in config['excluded_runs']

            has_samplesheet = False
            samplesheet_path = find_samplesheet(subdir)
            if samplesheet_path and os.path.exists(samplesheet_path):
                has_samplesheet = True

            conditions_checked = {
                "is_directory": subdir.is_dir(),
                "matches_nanopore_run_id_format": ((matches_gridion_regex is not None) or
                                                   (matches_promethion_regex is not None)),
                "analysis_not_already_initiated": analysis_not_already_initiated,
                "has_samplesheet": has_samplesheet,
                "not_excluded": not_excluded,
            }

            if check_upload_complete:
                conditions_checked["upload_complete"] = upload_complete

            conditions_met = list(conditions_checked.values())
            if all(conditions_met):
                logging.info(json.dumps({
                    "event_type": "run_directory_found",
                    "sequencing_run_id": run_id,
                    "run_directory_path": os.path.abspath(subdir.path)
                }))
                run = {}
                run['run_dir'] = os.path.abspath(subdir.path)
                run['sequencing_run_id'] = run_id
                run['instrument_type'] = instrument_type
                run['samplesheet'] = samplesheet_path
                yield run
            else:
                logging.debug(json.dumps({
                    "event_type": "directory_skipped",
                    "run_directory_path": os.path.abspath(subdir.path),
                    "conditions_checked": conditions_checked
                }))
                yield None


def scan(config: dict[str, object]) -> Iterator[Optional[dict[str, object]]]:
    """
    Scanning involves looking for all existing runs.

    :param config: Application config.
    :type config: dict[str, object]
    :return: A run directory to analyze, or None. Keys: ['run_dir', 'sequencing_run_id', 'instrument_type']
    :rtype: Iterator[Optional[dict[str, object]]]
    """
    logging.info(json.dumps({"event_type": "scan_start"}))
    for run_dir in find_run_dirs(config):    
        yield run_dir


def analyze_run(config: dict[str, object], run: dict[str, object]):
    """
    Initiate an analysis on one directory of fastq files. We assume that the directory of fastq files is named using
    a sequencing run ID.

    Runs the pipeline as defined in the config, with parameters configured for the run to be analyzed. Skips any
    analyses that have already been initiated (whether completed or not).

    Some pipelines may specify that they depend on the outputs of another through their 'dependencies' config.
    For those pipelines, we confirm that all of the upstream analyses that we depend on are complete, or
    the analysis will be skipped.

    :param config:
    :type config: dict[str, object]
    :param run: Dictionary describing the run to be analyzed.
                Keys: ['sequencing_run_id', 'fastq_directory', 'instrument_type', 'analysis_parameters']
    :type run: dict[str, object]
               Keys: ['sequencing_run_id', 'fastq_directory', 'instrument_type', 'analysis_parameters']
    :param analysis_type: The type of analysis to perform. Default is 'short', alternative is 'hybrid'.
    :type analysis_mode: str
    :return: None
    :rtype: NoneType
    """
    sequencing_run_id = run['sequencing_run_id']

    for pipeline in config['pipelines']:
        if pipeline is None:
            logging.error(json.dumps({
                "event_type": "analysis_skipped",
                "sequencing_run_id": sequencing_run_id,
                "reason": "pipeline_not_found"
            }))
            continue

        try:
            logging.debug(json.dumps({
                "event_type": "prepare_analysis_started",
                "sequencing_run_id": sequencing_run_id,
                "pipeline_name": pipeline['name']
            }))
            pipeline = pre_analysis.prepare_analysis(config, pipeline, run)
            if not pipeline:
                logging.error(json.dumps({"event_type": "prepare_analysis_failed", "sequencing_run_id": sequencing_run_id}))
                return 
        except Exception as e:
            logging.error(json.dumps({"event_type": "prepare_analysis_failed", "sequencing_run_id": sequencing_run_id, "pipeline_name": pipeline['name'], "error": str(e)}))
            return

        logging.debug(json.dumps({"event_type": "prepare_analysis_complete", "sequencing_run_id": sequencing_run_id, "pipeline_name": pipeline.get('name', "unknown")}))

        analysis_dependencies_complete = pre_analysis.check_analysis_dependencies_complete(config, pipeline, run)
        analysis_not_already_started = not os.path.exists(pipeline['parameters']['outdir'])
        conditions_checked = {
            'pipeline_dependencies_met': analysis_dependencies_complete,
            'analysis_not_already_started': analysis_not_already_started,
        }
        conditions_met = list(conditions_checked.values())

        if not all(conditions_met):
            logging.warning(json.dumps({
                "event_type": "analysis_skipped",
                "pipeline_name": pipeline['name'],
                "pipeline_version": pipeline['version'],
                "pipeline_dependencies": pipeline['dependencies'],
                "sequencing_run_id": sequencing_run_id,
                "conditions_checked": conditions_checked,
            }))
            continue

        if pipeline:
            analysis.run_pipeline(config, pipeline, run)
            post_analysis.post_analysis(config, pipeline, run)
        else:
            logging.error(json.dumps({"event_type": "analysis_skipped", "sequencing_run_id": sequencing_run_id, "reason": "analysis_preparation_failed"}))
            continue

    run_analysis_outdir = run['run_dir']
    
    send_notification_email(run_analysis_outdir, config['notification'])
