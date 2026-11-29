from pathlib import Path

from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.translation)
def compiled_catalogues(app_configs, **kwargs) -> list[Warning]:
    warnings = []
    for directory in settings.LOCALE_PATHS:
        for source in sorted(Path(directory).glob("*/LC_MESSAGES/*.po")):
            compiled = source.with_suffix(".mo")
            if not compiled.exists():
                message = f"The compiled catalogue {compiled} is missing."
            elif compiled.stat().st_mtime < source.stat().st_mtime:
                message = f"The compiled catalogue {compiled} is older than {source}."
            else:
                continue
            warnings.append(
                Warning(
                    message,
                    hint="Run uv run python tools/compile_translations.py.",
                    id="records.W001",
                )
            )
    return warnings
