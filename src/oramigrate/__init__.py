"""oramigrate: convert Oracle SQL to PostgreSQL and verify the migrated data."""

__version__ = "0.1.0"

from .converter import ConversionResult, Options, convert  # noqa: E402

__all__ = ["convert", "Options", "ConversionResult", "__version__"]
