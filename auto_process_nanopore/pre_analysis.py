import auto_process_nanopore.samplesheet as samplesheet

from auto_process_nanopore.analysis import OUTPUT_DIRNAME
from auto_process_nanopore.model import Pipeline, Run


def prepare_analysis(pipeline: Pipeline, run: Run) -> None:
    """
    Fill in the pipeline parameters that depend on the sequencing run.

    :param pipeline: The pipeline. Its parameters are modified in place.
    :param run: The sequencing run.
    :raises FileNotFoundError: If the sequencing run doesn't have exactly one samplesheet.
    :raises ValueError: If the pipeline isn't supported.
    """
    if pipeline.name != 'BCCDC-PHL/process-nanopore':
        raise ValueError(f"Pipeline not supported: {pipeline.name}")

    pipeline.parameters['run_dir'] = run.path
    pipeline.parameters['samplesheet'] = samplesheet.find_samplesheet(run)
    pipeline.parameters['outdir'] = run.path / OUTPUT_DIRNAME
