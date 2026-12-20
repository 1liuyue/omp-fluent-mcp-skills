---
id: omp-public/pitfalls/PF-PYFLUENT-043-FIELD-DATA
kind: pitfall
title: PF-PYFLUENT-043-FIELD-DATA
stage:
- L3
- L4
tags:
- pitfall
- pyfluent
- field-data
- api-break
summary: PyFluent 0.43 removed LiveFieldData.get_surface_data / get_scalar_field_data
  convenience methods; must use get_field_data(Request) objects instead.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- LiveFieldData['"]?\s+object has no attribute\s+['"]get_(surface|scalar_field|vector_field|pathlines_field)_data['"]
- has no attribute ['"]get_surface_data['"]
- has no attribute ['"]get_scalar_field_data['"]
code_patterns:
- \.field_data\.get_(surface|scalar_field|vector_field|pathlines_field)_data\(
auto_action: rewrite_field_data_to_request_api
---

## Symptom

Calling legacy PyFluent 0.38 convenience methods (`session.fields.field_data.get_surface_data(...)`, `get_scalar_field_data(...)`, `get_vector_field_data(...)`, or `get_pathlines_field_data(...)`) on PyFluent 0.43+ raises:

```
AttributeError: 'LiveFieldData' object has no attribute 'get_surface_data'
```

## Verified Fix

Migrate to the request-based API in `ansys.fluent.core.fields`:

```python
from ansys.fluent.core.fields import (
    ScalarFieldDataRequest,
    SurfaceDataType,
    SurfaceFieldDataRequest,
)

surface = session.fields.field_data.get_field_data(
    SurfaceFieldDataRequest(
        data_types=[
            SurfaceDataType.Vertices,
            SurfaceDataType.FacesConnectivity,
            SurfaceDataType.FacesNormal,
        ],
        surfaces=[name],
        flatten_connectivity=True,
    )
)[name]

face_vals = session.fields.field_data.get_field_data(
    ScalarFieldDataRequest(field_name="y-plus", surfaces=[wall], node_value=False)
)[wall]
```

Note: The returned mapping is keyed by surface name, and face-centered values (e.g., `y-plus`) require `node_value=False`.
