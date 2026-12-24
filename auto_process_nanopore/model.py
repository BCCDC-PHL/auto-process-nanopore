from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from typing import Optional

MAX_SCAN_INTERVAL_SECONDS = 365 * 24 * 3600


class InstrumentType(StrEnum):
    """
    Instrument type ('gridion', 'promethion' or 'unknown')
    """
    gridion   = "gridion"
    promethion = "promethion"
    unknown = "unknown"


@dataclass
class Pipeline:
    """
    A nextflow pipeline
    """
    name: str
    version: str
    parameters: dict = field(default_factory=dict)

    @property
    def short_name(self) -> str:
        return self.name.split('/')[-1]


@dataclass
class Config:
    """
    Main application config.
    """
    analysis_work_dir: Path
    pipelines: list[Pipeline]
    conda_cache_dir: Path
    run_parent_dirs: list[Path] = field(default_factory=list)
    notification: dict = field(default_factory=dict)
    scan_interval_seconds: float = 3600
    excluded_runs_list: Optional[Path] = None
    excluded_runs: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.scan_interval_seconds = float(self.scan_interval_seconds)
        self.run_parent_dirs = [Path(p) for p in self.run_parent_dirs]
        self.analysis_work_dir = Path(self.analysis_work_dir).absolute()
        self.conda_cache_dir = Path(self.conda_cache_dir)
        # There's one output directory for each sequencing run, so there can only be one pipeline.
        if len(self.pipelines) != 1:
            raise ValueError(f"Expected exactly one pipeline in the config, found {len(self.pipelines)}")
        # Also false for NaN
        if not 0 < self.scan_interval_seconds <= MAX_SCAN_INTERVAL_SECONDS:
            raise ValueError(f"Invalid scan_interval_seconds: {self.scan_interval_seconds}")

    @classmethod
    def from_dict(cls, data: dict):
        # Get all valid field names for this dataclass
        valid_fields = {f.name for f in fields(cls)}
        # Filter the input dictionary
        filtered_data = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered_data)


@dataclass
class Run:
    """
    A sequencing run directory that is ready to be analyzed.
    """
    sequencing_run_id: str
    path: Path
    instrument_type: InstrumentType
