"""Generate the decoder catalogue that the frontend tests use.

Run from backend, where every decoder can be loaded: python -m tests.catalogfixture
"""

import json
from pathlib import Path

from pipeline.registries.decoderregistry import decoder_registry

CATALOG = Path(__file__).parent / "fixtures" / "decodercatalog.json"

if __name__ == "__main__":
    # One line for each decoder, so that a change shows which one it is about.
    lines = [json.dumps(decoder) for decoder in decoder_registry.describe_decoders()["decoders"]]
    CATALOG.write_text("[\n" + ",\n".join(lines) + "\n]\n")
