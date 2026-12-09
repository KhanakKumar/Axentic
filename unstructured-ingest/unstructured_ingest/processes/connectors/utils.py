import json
from datetime import datetime
from typing import Any, Union

from dateutil import parser
from pydantic import ValidationError

from unstructured_ingest.utils.chunking import elements_from_base64_gzipped_json


def conform_string_to_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        return json.loads(value)
    raise ValidationError(f"Input could not be mapped to a valid dict: {value}")