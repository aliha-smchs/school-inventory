"""Column definitions for exports. Item exports use the same columns the item importer reads."""

ITEM_COLUMNS = [
    ("tag", lambda i: i.tag),
    ("department", lambda i: i.department.code),
    ("category", lambda i: i.category.name),
    ("kind", lambda i: i.kind),
    ("name", lambda i: i.name),
    ("status", lambda i: i.status),
    ("condition", lambda i: i.condition),
    ("location", lambda i: i.home_location.name if i.home_location_id else ""),
    ("serial_number", lambda i: i.serial_number),
    ("manufacturer", lambda i: i.manufacturer),
    ("model", lambda i: i.model_number),
    ("supplier", lambda i: i.supplier),
    ("funding_source", lambda i: i.funding_source),
    ("purchase_date", lambda i: i.purchase_date),
    ("purchase_cost", lambda i: i.purchase_cost),
    ("warranty_until", lambda i: i.warranty_until),
    ("next_service_due", lambda i: i.next_service_due),
    ("unit", lambda i: i.unit),
    ("reorder_level", lambda i: i.reorder_level),
    ("on_hand", lambda i: i.current_on_hand() if i.is_stock else None),
    ("seat_count", lambda i: i.seat_count),
    ("expires_on", lambda i: i.expires_on),
    ("notes", lambda i: i.notes),
]

# Read-only columns: exported for information, ignored on import.
READ_ONLY_COLUMNS = {"status", "on_hand"}


def item_table(items):
    items = list(items)
    spec_keys = []
    for item in items:
        for spec in item.category.custom_fields or []:
            if spec["key"] not in spec_keys:
                spec_keys.append(spec["key"])
        for key in item.specs or {}:
            if key not in spec_keys:
                spec_keys.append(key)
    headers = [name for name, _ in ITEM_COLUMNS] + [f"spec:{key}" for key in spec_keys]
    rows = [
        [getter(item) for _, getter in ITEM_COLUMNS] + [(item.specs or {}).get(key, "") for key in spec_keys]
        for item in items
    ]
    return headers, rows
