"""The base for API schemas.

`json_schema_serialization_defaults_required`: in the OpenAPI document, a field with a default is
optional in requests (`-Input` schemas) but always present in responses (`-Output` schemas), which
is exactly how the API behaves. The console's generated types depend on that distinction.
"""

from pydantic import BaseModel, ConfigDict


class Schema(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
