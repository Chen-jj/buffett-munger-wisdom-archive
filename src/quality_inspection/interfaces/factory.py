"""Public composition, read-only verification, and R7 refresh."""

from .workflow import (
    QualityInspectionCommand,
    QualityInspectionCommandHandler,
    QualityInspectionOutcome,
    QualityInspectionR7Command,
)

__all__ = [
    "QualityInspectionCommand",
    "QualityInspectionR7Command",
    "QualityInspectionOutcome",
    "QualityInspectionCommandHandler",
    "build_quality_inspection_handler",
    "verify_quality_inspection",
    "refresh_quality_inspection_r7",
]


def build_quality_inspection_handler(**kwargs) -> QualityInspectionCommandHandler:
    from quality_inspection.infrastructure.composition import build_quality_inspection_handler as build

    return build(**kwargs)


def verify_quality_inspection(
    command: QualityInspectionCommand, *, output_root: str = "output",
) -> QualityInspectionOutcome:
    return build_quality_inspection_handler(output_root=output_root).verify(command)


def refresh_quality_inspection_r7(
    command: QualityInspectionR7Command, *, output_root: str = "output", media_auditor=None,
) -> QualityInspectionOutcome:
    return build_quality_inspection_handler(output_root=output_root, media_auditor=media_auditor).refresh_r7(command)
