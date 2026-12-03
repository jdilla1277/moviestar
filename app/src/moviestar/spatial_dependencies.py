"""Keep local spatial media libraries out of the lightweight account client."""


def require_spatial_dependencies():
    try:
        import av
        import numpy
    except ImportError as exc:
        raise ValueError(
            "Spatial rendering dependencies are not installed. Run "
            "python -m pip install 'moviestar[spatial]' in this environment. "
            "Speech recognition is a separate 'transcribe' extra."
        ) from exc
