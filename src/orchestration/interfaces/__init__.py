from orchestration.domain.models import MediaSelection, PipelineCommand, STAGES


def build_pipeline_handler(*, runtime=None, translation_config_path=None):
    from orchestration.infrastructure.composition import build_pipeline_handler as build
    return build(runtime=runtime, translation_config_path=translation_config_path)
