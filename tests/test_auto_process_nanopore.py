import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from pathlib import Path
from unittest import mock

import auto_process_nanopore.__main__ as main
import auto_process_nanopore.analysis as analysis
import auto_process_nanopore.notification as notification

from auto_process_nanopore.config import load_config
from auto_process_nanopore.instrument import determine_instrument_type

ROOT_DIR = Path(__file__).resolve().parent.parent
RUN_1 = '20240401_1200_X1_FAX12345_abcdef12'
RUN_2 = '20260828_1544_P2S_00020-A_PAU96455_44eda675'

# Runs the commands in 'nextflow_script', with $OUTDIR set. Records how it was called.
FAKE_NEXTFLOW = '''#!/bin/bash
if [ "$1" = -version ]; then echo "  version 26.10.7 build 1"; exit; fi
echo "$@" >> "$FAKE_NEXTFLOW_DIR/calls.txt"
while [ $# -gt 0 ]; do [ "$1" = --outdir ] && OUTDIR=$2; shift; done
. "$FAKE_NEXTFLOW_DIR/nextflow_script"
'''


class ServiceTestCase(unittest.TestCase):
    """
    Sets up a fake nextflow, and a config, in a temporary directory.
    """
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.config = {
            'run_parent_dirs': [str(self.dir / 'runs')],
            'analysis_work_dir': str(self.dir / 'work'),
            'conda_cache_dir': str(self.dir / 'conda'),
            'pipelines': [{'name': 'BCCDC-PHL/process-nanopore', 'version': 'v0.1.0', 'parameters': {}}],
        }
        self.write_config()
        self.write('bin/nextflow', FAKE_NEXTFLOW).chmod(0o755)
        self.nextflow('touch $OUTDIR/S1_barcode01_RL.fastq.gz')

        for patch in [
            mock.patch.dict(os.environ, {'PATH': f"{self.dir / 'bin'}:/usr/bin:/bin", 'FAKE_NEXTFLOW_DIR': str(self.dir)}),
            mock.patch.object(analysis, 'POLL_INTERVAL_SECONDS', 0.02),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def write(self, path, text='{}'):
        path = self.dir / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def write_config(self):
        self.config_path = self.write('config.json', json.dumps(self.config))

    def nextflow(self, script):
        self.write('nextflow_script', script)

    def calls(self):
        path = self.dir / 'calls.txt'
        return path.read_text().splitlines() if path.exists() else []

    def run_dir(self, run_id=RUN_1):
        return self.dir / 'runs' / run_id

    def outdir(self, run_id=RUN_1):
        return self.run_dir(run_id) / 'fastq_pass_combined'

    def add_run(self, run_id=RUN_1, upload_complete=True, samplesheet=True):
        self.write(f'runs/{run_id}/fastq_pass/S1_cpo/x.fastq.gz', '')
        if samplesheet:
            self.write(f'runs/{run_id}/sample_sheet_1.csv', 'alias,barcode\nS1_cpo,barcode01\n')
        if upload_complete:
            self.write(f'runs/{run_id}/upload_complete.json')

    def is_complete(self, run_id=RUN_1):
        return (self.run_dir(run_id) / 'combine_fastq_complete.json').exists()

    def work_dirs(self):
        path = self.dir / 'work'
        return os.listdir(path) if path.exists() else []

    def scan(self):
        main.run_scan(self.config_path, load_config(self.config_path), threading.Event())


class TestAnalysis(ServiceTestCase):
    def test_complete(self):
        self.add_run(RUN_1)
        self.add_run(RUN_2)
        self.scan()
        for run_id in [RUN_1, RUN_2]:
            self.assertTrue(self.is_complete(run_id))
            self.assertEqual(['S1_barcode01_RL.fastq.gz'], os.listdir(self.outdir(run_id)))
        self.assertEqual([], self.work_dirs())
        call = next(call for call in self.calls() if RUN_1 in call)
        self.assertIn(' run BCCDC-PHL/process-nanopore -r v0.1.0 ', call)
        self.assertIn(f"--run_dir {self.run_dir()} --samplesheet {self.run_dir() / 'sample_sheet_1.csv'} --outdir {self.outdir()}", call)

        self.scan()
        self.assertEqual(2, len(self.calls()))

    def test_failure_is_recorded_and_can_be_retried(self):
        self.add_run()
        self.nextflow('echo "it broke"; exit 3')
        self.scan()
        self.assertFalse(self.is_complete())
        failed = json.loads((self.outdir() / 'analysis_failed.json').read_text())
        self.assertEqual((3, 'it broke\n'), (failed['exit_status'], failed['nextflow_output']))
        self.assertEqual([Path(failed['analysis_work_dir']).name], self.work_dirs())
        self.scan()
        self.assertEqual(1, len(self.calls()))

        self.nextflow('')
        (self.outdir() / 'analysis_failed.json').unlink()
        self.outdir().rmdir()
        self.scan()
        self.assertTrue(self.is_complete())

    def test_nextflow_cannot_be_started(self):
        self.add_run()
        (self.dir / 'bin' / 'nextflow').unlink()
        self.scan()
        self.assertFalse(self.outdir().exists())
        self.assertEqual([], self.work_dirs())

    def test_runs_that_are_not_ready(self):
        self.add_run('20240401_1200_X1_FAX12345_abcdef13', upload_complete=False)
        self.add_run('20240401_1200_X1_FAX12345_abcdef14', samplesheet=False)
        self.add_run(RUN_1 + '_old')
        self.add_run(RUN_2)
        self.config['excluded_runs_list'] = str(self.write('excluded.csv', RUN_2 + '\n'))
        self.write_config()
        # Output from something else, such as an earlier version
        self.add_run(RUN_1)
        self.write(f'runs/{RUN_1}/fastq_pass_combined/S1.fastq.gz', '')
        self.scan()
        self.assertEqual([], self.calls())
        self.assertEqual(['S1.fastq.gz'], os.listdir(self.outdir()))

    def add_in_progress(self, **kwargs):
        # A process that has already exited
        process = subprocess.Popen(['true'])
        process.wait()
        work_dir = self.write('work/work-1/file', '').parent
        self.write(f'runs/{RUN_1}/fastq_pass_combined/analysis_in_progress.json', json.dumps(
            {'hostname': socket.gethostname(), 'pid': process.pid, 'nextflow_pid': None, 'work_dir': str(work_dir), **kwargs}))

    def test_analysis_that_was_killed_is_started_again(self):
        self.add_run()
        self.add_in_progress()
        self.scan()
        self.assertTrue(self.is_complete())
        self.assertEqual([], self.work_dirs())

    def test_analysis_that_may_be_running_is_left_alone(self):
        self.add_run()
        for in_progress in [{'pid': os.getppid()}, {'nextflow_pid': os.getppid()}, {'hostname': 'other'}]:
            with self.subTest(in_progress=in_progress):
                self.add_in_progress(**in_progress)
                self.scan()
                self.assertEqual([], self.calls())
                self.assertEqual(['work-1'], self.work_dirs())


class TestNotification(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.config['notification'] = {
            'send_notification_emails': True,
            'recipient_email_addresses': ['someone@example.org'],
            'system_config_file': str(self.write('system.json', json.dumps({
                'auth_url': 'https://auth.invalid', 'email_url': 'https://email.invalid',
                'client_id': 'id', 'client_secret': 'secret', 'sender_email': 'sender@example.org'}))),
        }
        self.write_config()
        post = mock.patch.object(notification.requests, 'post')
        self.post = post.start()
        self.post.return_value.json.return_value = {'access_token': 'token'}
        self.addCleanup(post.stop)

    def test_email_is_sent(self):
        self.add_run()
        self.scan()
        self.assertEqual(['https://auth.invalid', 'https://email.invalid'], [call.args[0] for call in self.post.call_args_list])
        email = self.post.call_args.kwargs['json']['email']
        self.assertIn(RUN_1, email['subject'])
        for text in ['<td>S1</td>', '<td>barcode01</td>', 'v0.1.0']:
            self.assertIn(text, email['body'])

    def test_not_sent_if_disabled_or_failed(self):
        self.add_run(RUN_1)
        self.nextflow('exit 1')
        self.scan()
        self.config['notification']['send_notification_emails'] = False
        self.write_config()
        self.add_run(RUN_2)
        self.nextflow('')
        self.scan()
        self.assertTrue(self.is_complete(RUN_2))
        self.post.assert_not_called()

    def test_email_failure_does_not_affect_the_analysis(self):
        self.post.side_effect = OSError
        self.add_run()
        self.scan()
        self.scan()
        self.assertTrue(self.is_complete())
        self.assertEqual(1, len(self.calls()))


class TestService(ServiceTestCase):
    def start(self, *args):
        process = subprocess.Popen(
            [sys.executable, '-m', 'auto_process_nanopore', '--config', self.config_path, *args],
            cwd=ROOT_DIR, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def events(self, process):
        return [json.loads(line)['message']['event_type'] for line in process.stdout]

    def wait_for_file(self, name):
        for _ in range(500):
            if (self.dir / name).exists():
                return
            time.sleep(0.02)
        self.fail(f'{name} not found')

    def test_pipeline_is_stopped_cleanly_and_redone(self):
        self.add_run()
        self.nextflow('trap "touch $FAKE_NEXTFLOW_DIR/stopped; exit 143" TERM; touch $FAKE_NEXTFLOW_DIR/running; while true; do sleep 0.1; done')
        process = self.start()
        self.wait_for_file('running')
        process.send_signal(signal.SIGTERM)
        events = self.events(process)
        self.assertEqual(0, process.wait(timeout=30))
        self.assertEqual(['shutdown_requested', 'analysis_interrupted', 'scan_interrupted', 'shutdown_complete'], events[-4:])
        self.assertTrue((self.dir / 'stopped').exists())
        self.assertFalse(self.outdir().exists())
        self.assertEqual([], self.work_dirs())

        self.nextflow('')
        self.scan()
        self.assertTrue(self.is_complete())

    def test_startup_failures(self):
        (self.dir / 'bin' / 'nextflow').unlink()
        process = self.start()
        self.assertEqual('startup_failed', self.events(process)[-1])
        self.assertEqual(1, process.wait(timeout=30))
        self.write('config.json', '{}')
        process = self.start()
        self.assertEqual(['load_config_failed'], self.events(process))
        self.assertEqual(1, process.wait(timeout=30))

    def test_log_file(self):
        self.add_run()
        log_file = self.dir / 'logs' / 'x.jsonl'
        process = self.start('--once', '--log-file', log_file)
        self.assertEqual([], self.events(process))
        entries = [json.loads(line)['message'] for line in log_file.read_text().splitlines()]
        self.assertIn('analysis_complete', [entry['event_type'] for entry in entries])
        programs, = [entry for entry in entries if entry['event_type'] == 'programs_found']
        self.assertEqual((str(self.dir / 'bin' / 'nextflow'), 'version 26.10.7 build 1'), (programs['nextflow'], programs['nextflow_version']))


class TestConfig(ServiceTestCase):
    def test_config_template(self):
        config = load_config(ROOT_DIR / 'config-template.json')
        self.assertEqual(('process-nanopore', 'v0.1.0'), (config.pipelines[0].short_name, config.pipelines[0].version))

    def test_earlier_pipeline_keys(self):
        self.config['pipelines'] = [{'pipeline_name': 'a/b', 'pipeline_version': 'v1', 'pipeline_parameters': {'x': None}}]
        self.write_config()
        self.assertEqual({'x': None}, load_config(self.config_path).pipelines[0].parameters)

    def test_invalid_values(self):
        for key, value in [('pipelines', []), ('scan_interval_seconds', 0), ('scan_interval_seconds', 'nan')]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.write('invalid.json', json.dumps({**self.config, key: value}))
                load_config(self.dir / 'invalid.json')

    def test_instrument_type(self):
        for run_id, instrument_type in [
            (RUN_1, 'gridion'), (RUN_2, 'promethion'), ('20261012_1400_P2S_01234-1_PBA55555_0f1e2d3c', 'promethion'),
            (RUN_1 + '_old', 'unknown'), ('reports', 'unknown'),
        ]:
            self.assertEqual(instrument_type, determine_instrument_type(run_id))


if __name__ == '__main__':
    unittest.main()
