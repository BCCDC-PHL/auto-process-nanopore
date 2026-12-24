import json
import uuid

from importlib.resources import files

import requests

from jinja2 import BaseLoader, Environment
from requests.auth import HTTPBasicAuth

from auto_process_nanopore.analysis import COMPLETE_FILENAME, OUTPUT_DIRNAME
from auto_process_nanopore.model import Run

REQUEST_TIMEOUT_SECONDS = 60


def _get_access_token(notification_config: dict) -> str:
    """
    Get an access token from the MCMS auth service.

    :param notification_config: Required keys are: ['auth_url', 'client_id', 'client_secret'].
    :return: The access token.
    """
    client_id = notification_config['client_id']
    response = requests.post(
        notification_config['auth_url'],
        data={"client_id": client_id, "grant_type": "client_credentials"},
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        auth=HTTPBasicAuth(client_id, notification_config['client_secret']),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    return response.json()['access_token']


def _collect_email_data(run: Run) -> dict:
    """
    Collect the data that's needed by the email template.

    :param run: A sequencing run whose analysis is complete.
    :return: Data to be included in the email.
    """
    outdir = run.path / OUTPUT_DIRNAME
    analysis_complete = json.loads((run.path / COMPLETE_FILENAME).read_text())

    # Files are named <library ID>_<barcode>_RL.fastq.gz
    libraries = []
    for fastq_path in sorted(outdir.glob('*_*_RL.fastq.gz')):
        library_id, barcode = fastq_path.name.removesuffix('_RL.fastq.gz').rsplit('_', 1)
        libraries.append({'library_id': library_id, 'barcode': barcode})

    analysis_id = None
    for nextflow_log_path in outdir.glob('*_nextflow.log'):
        with open(nextflow_log_path, 'r', errors='replace') as f:
            analysis_id = next((line.split()[-1] for line in f if 'Session UUID' in line), None)

    return {
        'sequencing_run_id': run.sequencing_run_id,
        'libraries': libraries,
        'pipelines': [{
            'name': analysis_complete['pipeline_name'],
            'repo': f"https://github.com/{analysis_complete['pipeline_name']}",
            'version': analysis_complete['pipeline_version'],
            'analysis_id': analysis_id,
            'timestamp_analysis_start': analysis_complete['timestamp_analysis_start'],
            'timestamp_analysis_complete': analysis_complete['timestamp_analysis_complete'],
        }],
    }


def _prepare_email(email_data: dict, notification_config: dict) -> dict:
    """
    Prepare the body of the request to the email service.
    """
    template_path = files("auto_process_nanopore").joinpath("templates", "notification_email.html")
    template = Environment(loader=BaseLoader(), autoescape=True).from_string(template_path.read_text())
    subject_tag = notification_config.get('subject_tag', "auto-process-nanopore")

    return {
        "messageId": str(uuid.uuid4()),
        "from": notification_config['sender_email'],
        "email": {
            "to": notification_config['recipient_email_addresses'],
            "subject": f"[{subject_tag}] Analysis Complete: {email_data['sequencing_run_id']}",
            "bodyType": "html",
            "body": template.render(email_data),
        }
    }


def send_notification_email(run: Run, notification_config: dict) -> None:
    """
    Send an email to say that a sequencing run's analysis is complete. Raises an exception if it can't be sent.

    :param run: A sequencing run whose analysis is complete.
    :param notification_config: The `notification` section of the config, including the contents of the `system_config_file`.
    """
    email = _prepare_email(_collect_email_data(run), notification_config)
    access_token = _get_access_token(notification_config)
    response = requests.post(
        notification_config['email_url'],
        json=email,
        headers={"Accept": "application/json", "Authorization": f"Bearer {access_token}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
