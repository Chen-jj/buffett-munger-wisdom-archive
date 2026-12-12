"""Pure libass font selection diagnostic fixture."""

from archive_core.interfaces import resolve_font_path


def selection(identity, index=-1, *, weight=None, memory=False):
    weight = identity.spec.weight if weight is None else weight
    target = identity.postscript_name if memory else resolve_font_path(identity.spec.path)
    loading = f"Loading font file '{resolve_font_path(identity.spec.path)}'\n" if memory else ""
    return (f"{loading}[Parsed_ass_0 @ 0x123] fontselect: ({identity.spec.ass_fontname}, {weight}, 0) -> "
            f"{target}, {index}, {identity.postscript_name}")
