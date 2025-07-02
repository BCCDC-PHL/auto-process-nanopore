import argparse
import datetime
import glob
import json
import logging
import os
import uuid

from pathlib import Path

import requests
from requests.auth import HTTPBasicAuth

from jinja2 import Environment, Template
from jinja2 import BaseLoader
from importlib.resources import files

import auto_process_nanopore.parsers as parsers
from auto_process_nanopore.config import load_config


def _get_access_token(email_config: dict):
    """
    Get an access token from the MCMS auth service.

    :param config: A dict containing the MCMS auth service URL, client ID, and client secret.
                   Required keys are: ['auth_url', 'client_id', 'client_secret'].
    :type config: dict
    :return: A dict containing the access token and other info.
             Keys are: ['access_token', 'token_type', 'expires_in', 'timestamp_token_received'].
    :rtype: dict
    """
    auth_url = email_config['auth_url']
    client_id = email_config['client_id']
    client_secret = email_config['client_secret']

    auth = HTTPBasicAuth(client_id, client_secret)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    data = {
        "client_id": client_id,
        "grant_type": "client_credentials",
    }
    response = requests.post(auth_url, data=data, headers=headers, auth=auth)
    response_json = {}
    if response.status_code == 200:
        response_json = response.json()
        timestamp = datetime.datetime.now().isoformat()
        response_json['timestamp_token_received'] = timestamp
    else:
        logging.error(json.dumps({
            'event_type': 'email_authentication_failed',
            'status_code': response.status_code,
            'message': response.text
        }))
        return None

    access_token = response_json['access_token']

    return access_token


def _prepare_email_body(email_data: dict, notification_config: dict):
    """
    """
    message_id = str(uuid.uuid4())
    sender_email = notification_config['sender_email']
    recipients = notification_config['recipient_email_addresses']
    sequencing_run_id = email_data['sequencing_run_id']
    subject_tag = notification_config.get('subject_tag', "auto-process-nanopore")
    subject = f"[{subject_tag}] Analysis Complete: {sequencing_run_id}"

    template_path = files("auto_process_nanopore.templates").joinpath("notification_email.html")
    
    template_text = template_path.read_text()

    env = Environment(loader=BaseLoader())
    template = env.from_string(template_text)

    body = template.render(email_data)
    
    email_request_body = {
        "messageId": message_id,
        "from": sender_email,
        "email": {
            "to": recipients,
            "subject": subject,
            "bodyType": "html",
            "body": body,
        }
    }

    return email_request_body


def _collect_email_data(analysis_dir: Path) -> dict:
    """
    Collect any relevant info needed from the analysis output dir.

    :param analysis_dir: Analysis dir to collect data from
    :type analysis_dir: Path
    :return: Data to be included in the email
    :rtype: dict
    """
    email_data = {}
    run_dir = os.path.dirname(analysis_dir)
    sequencing_run_id = os.path.basename(run_dir)
    email_data['sequencing_run_id'] = sequencing_run_id
    
    libraries_by_library_id = {}
    fastq_glob = os.path.join(run_dir, 'fastq_pass_combined', '*.fastq.gz')
    fastqs = glob.glob(fastq_glob)
    for fastq in fastqs:
        fastq_filename = os.path.basename(fastq)
        fastq_filename_split = fastq_filename.split('_')
        library_id = fastq_filename_split[0]
        barcode = fastq_filename_split[1]
        libraries_by_library_id[library_id] = {
            'library_id': library_id,
            'barcode': barcode,
        }
    
    email_data['libraries'] = []
    library_ids_sorted = list(sorted(libraries_by_library_id.keys()))
    for library_id in library_ids_sorted:
        library_data = libraries_by_library_id[library_id]
        email_data['libraries'].append(library_data)

    analysis_id = None
    nextflow_log_glob = os.path.join(analysis_dir, '*_process-nanopore_nextflow.log')
    nextflow_logs = glob.glob(nextflow_log_glob)
    if nextflow_logs and len(nextflow_logs) == 1:
        nextflow_log = nextflow_logs[0]
        with open(nextflow_log, 'r') as f:
            for line in f:
                if 'Session UUID' in line:
                    line_split = line.split()
                    analysis_id = line_split[-1].strip()
                    break

    timestamp_analysis_start = None
    timestamp_analysis_complete = None
    analysis_complete_path = os.path.join(analysis_dir, 'analysis_complete.json')
    if os.path.exists(analysis_complete_path):
        with open(analysis_complete_path, 'r') as f:
            try:
                analysis_complete = json.load(f)
                timestamp_analysis_start = analysis_complete.get('timestamp_analysis_start', None)
                timestamp_analysis_complete = analysis_complete.get('timestamp_analysis_complete', None)
            except Exception as e:
                logging.error(json.dumps({"event_type": "parse_analysis_complete_failed", analysis_complete_path: analysis_complete_path}))
                pass
            
    # Should pull this from the outputs somehow...
    email_data['pipelines'] = [
        {
            'name': 'BCCDC-PHL/process-nanopore',
            'repo': 'https://github.com/BCCDC-PHL/process-nanopore',
            'version': 'v0.1.0',
            'analysis_id': analysis_id,
            'timestamp_analysis_start': timestamp_analysis_start,
            'timestamp_analysis_complete': timestamp_analysis_complete,
        }
    ]
    

    return email_data
    

def send_notification_email(analysis_dir: Path, notification_config: dict):
    """
    Collect relevant data from an analysis output dir
    """
    access_token = _get_access_token(notification_config)
    if not access_token:
        return None

    email_data = _collect_email_data(analysis_dir)
    email_body = _prepare_email_body(email_data, notification_config)
    email_url = notification_config['email_url']
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": "Bearer " + access_token,
    }

    response = requests.post(email_url, data=json.dumps(email_body), headers=headers)

    return None



def main(args):
    config = load_config(args.config)
    send_notification_email(args.analysis_outdir, config['notification'])
    

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--analysis-outdir')
    parser.add_argument('-c', '--config')
    args = parser.parse_args()
    main(args)
