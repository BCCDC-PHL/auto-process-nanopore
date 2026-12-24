import glob
import logging

from pathlib import Path

from auto_process_nanopore.model import Run

log = logging.getLogger(__name__)

def find_samplesheet(run: Run) -> Path:
    """
    Given a sequencing run, find its sample_sheet.csv file.
    Raises FileNotFoundError if not found, or if multiple samplesheets found.
    """
    samplesheet_path = Path()
    samplesheet_glob = str(run.path / "sample_sheet*.csv")
    samplesheets = glob.glob(samplesheet_glob)
    if len(samplesheets) == 0:
        log.error({
            'event_type': 'failed_to_find_samplesheet',
            'samplesheet_glob':
            samplesheet_glob
        })
        raise FileNotFoundError(f"Failed to find samplesheet using glob: {samplesheet_glob}")
    elif len(samplesheets) > 1:
        log.error({
            'event_type': 'found_multiple_samplesheets',
            'samplesheet_glob': samplesheet_glob
        })
        raise FileNotFoundError(f"Found multiple samplesheets using glob: {samplesheet_glob}")
    elif len(samplesheets) == 1:
        samplesheet_path = Path(samplesheets[0])

    return samplesheet_path
