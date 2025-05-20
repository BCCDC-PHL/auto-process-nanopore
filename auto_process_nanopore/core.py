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

            conditions_checked = {
                "is_directory": subdir.is_dir(),
                "matches_nanopore_run_id_format": ((matches_gridion_regex is not None) or
                                                   (matches_promethion_regex is not None)),
                "analysis_not_already_initiated": analysis_not_already_initiated,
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


def analyze_run(config, run):
    """
    Initiate an analysis on one directory of fastq files.
    
    :param config: Application config.
    :type config: dict[str, object]
    :param run: Sequencing run. Keys: ['run_dir', 'sequencing_run_id', 'instrument_type']
    :type run: dict[str, str]
    :return: None
    :rtype: None
    """
    run_dir = run['run_dir']
    sequencing_run_id = run['sequencing_run_id']
    base_analysis_outdir = run_dir
    base_analysis_work_dir = config['analysis_work_dir']
    
    for pipeline in config['pipelines']:
        pipeline_parameters = pipeline['pipeline_parameters']
        pipeline_short_name = pipeline['pipeline_name'].split('/')[1].replace('_', '-')
        pipeline_minor_version = '.'.join(pipeline['pipeline_version'].split('.')[0:2])
        analysis_timestamp = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
        analysis_run_id = run['sequencing_run_id']
        analysis_output_dir = os.path.join(base_analysis_outdir, 'fastq_pass_combined')
        run['outdir'] = analysis_output_dir
        
        analysis_work_dir = os.path.abspath(os.path.join(
            base_analysis_work_dir, 'work-' + analysis_run_id + '-' + analysis_timestamp
        ))
        analysis_trace_path = os.path.abspath(os.path.join(
            analysis_output_dir, f"{analysis_run_id}_{pipeline_short_name}_trace.tsv"
        ))
        analysis_log_path = os.path.abspath(os.path.join(
            analysis_output_dir, f"{analysis_run_id}_{pipeline_short_name}_nextflow.log"
        ))
        analysis_report_path = os.path.abspath(os.path.join(
            analysis_output_dir, f"{analysis_run_id}_{pipeline_short_name}_report.html"
        ))
        analysis_timeline_path = os.path.abspath(os.path.join(
            analysis_output_dir, f"{analysis_run_id}_{pipeline_short_name}_timeline.html"
        ))

        sample_sheet_glob = os.path.join(run_dir, 'sample_sheet*.csv')
        sample_sheets = glob.glob(sample_sheet_glob)
        sample_sheet_path = None
        if len(sample_sheets) == 1:
            sample_sheet_path = sample_sheets[0]
            run['samplesheet'] = os.path.abspath(sample_sheet_path)
        else:
            logging.error(json.dumps({
                "event_type": "prepare_analysis_failed",
                "sequencing_run_id": sequencing_run_id,
                "num_samplesheets_found": len(sample_sheets),
            }))
            return None
            
        
        pipeline_command = [
            'nextflow',
            '-log', analysis_log_path,
            'run',
            pipeline['pipeline_name'],
            '-r', pipeline['pipeline_version'],
            '-profile', 'conda',
            '--cache', os.path.join(os.path.expanduser('~'), '.conda/envs'),
            '-work-dir', analysis_work_dir,
            '-with-trace', analysis_trace_path,
            '-with-report', analysis_report_path,
            '-with-timeline', analysis_timeline_path,
        ]

        for flag, config_value in pipeline_parameters.items():
            if config_value is None:
                value = run[flag]
            else:
                value = config_value
            pipeline_command += ['--' + flag, value]
            pipeline_command = list(map(str, pipeline_command))
        logging.info(json.dumps({
            "event_type": "analysis_started",
            "sequencing_run_id": analysis_run_id,
            "pipeline_command": " ".join(pipeline_command)
        }))

        try:
            os.makedirs(analysis_work_dir)
            subprocess.run(pipeline_command, capture_output=False, check=True, cwd=analysis_work_dir)
            logging.info(json.dumps({
                "event_type": "analysis_completed",
                "sequencing_run_id": analysis_run_id,
                "pipeline_command": " ".join(pipeline_command)
            }))

            shutil.rmtree(analysis_work_dir, ignore_errors=True)
            logging.info(json.dumps({
                "event_type": "analysis_work_dir_deleted",
                "sequencing_run_id": analysis_run_id,
                "analysis_work_dir_path": analysis_work_dir
            }))
        except subprocess.CalledProcessError as e:
            logging.error(json.dumps({
                "event_type": "analysis_failed",
                "sequencing_run_id": analysis_run_id,
                "pipeline_command": " ".join(pipeline_command)
            }))
        except OSError as e:
            logging.error(json.dumps({
                "event_type": "delete_analysis_work_dir_failed",
                "sequencing_run_id": analysis_run_id,
                "analysis_work_dir_path": analysis_work_dir
            }))
