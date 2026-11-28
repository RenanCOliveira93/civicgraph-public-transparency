"""JSON Schema export of the record contracts (committed under ``contracts/schemas``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from civicgraph.contracts.records import ALL_RECORD_TYPES, SourceRecord

SCHEMA_DIR = Path("contracts/schemas")


def schema_for(record_type: type[SourceRecord]) -> dict[str, Any]:
    schema = record_type.model_json_schema(mode="validation")
    schema["$id"] = f"https://civicgraph.dev/contracts/{record_type.RECORD_TYPE}.json"
    schema["x-record-type"] = record_type.RECORD_TYPE
    schema["x-contract-version"] = record_type.CONTRACT_VERSION
    return schema


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def export_schemas(target: Path = SCHEMA_DIR) -> list[Path]:
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for record_type in ALL_RECORD_TYPES:
        path = target / f"{record_type.RECORD_TYPE}.json"
        path.write_text(render(schema_for(record_type)), encoding="utf-8")
        written.append(path)
    return written
