#!/usr/bin/env python3
"""Export the private FastAPI application's OpenAPI document deterministically."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from flo.api.health import app
from flo.modules.customfields.schemas import DocumentTagRead, FieldFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def document() -> dict:
    spec = app.openapi()
    # No route returns a document's tags yet (E16-S07 follow-up 1); publish the model for clients.
    schemas = spec["components"]["schemas"]
    model = DocumentTagRead.model_json_schema(
        mode="serialization", ref_template="#/components/schemas/{model}"
    )
    schemas.update(model.pop("$defs", {}))
    schemas.setdefault("DocumentTagRead", model)
    # The project grid's `cf` query parameter is a JSON string of these.
    wanted = FieldFilter.model_json_schema(ref_template="#/components/schemas/{model}")
    schemas.update(wanted.pop("$defs", {}))
    schemas.setdefault("FieldFilter", wanted)
    return spec


def main() -> None:
    args = parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(document(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
