"""
The example spreadsheet offered on the item import page. It is built from the categories the
user can import into: one column per custom field, and drop-down lists where values are fixed.
"""

import io

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation

from inventory.models import Condition, Kind

from .importers import SPEC_COLUMN_PREFIX, ItemImporter, column_slug, spec_label

DROPDOWN_ROWS = 2000  # data rows that get the drop-down lists
DATE = "yyyy-mm-dd"
TEXT = "@"  # keeps serial numbers, ISBNs and leading zeros as typed
ALL = (Kind.ASSET, Kind.STOCK, Kind.LICENSE)
REQUIRED = {"Department", "Category", "Name"}

# (header, kinds it applies to, cell format, note). Each header reads as an ItemImporter column.
STANDARD_COLUMNS = [
    ("Department", ALL, None, "Required for new items: the department code."),
    ("Category", ALL, None, "Required for new items. It decides which custom field columns apply."),
    ("Name", ALL, None, "Required."),
    ("Tag", ALL, TEXT, "Leave empty to generate a tag. An existing tag updates that item instead."),
    ("Condition", (Kind.ASSET,), None, "Empty means Good."),
    ("Location", ALL, None, "The room the item belongs in. It must already exist."),
    ("Serial number", (Kind.ASSET,), TEXT, ""),
    ("MAC address", (Kind.ASSET,), TEXT, "The device's MAC ID, e.g. 3C:22:FB:1A:2B:4C."),
    ("Manufacturer", ALL, None, ""),
    ("Model", ALL, TEXT, ""),
    ("Supplier", ALL, None, ""),
    ("Purchase date", ALL, DATE, "A date, e.g. 2025-08-20."),
    ("Purchase cost", ALL, None, "A number, without the currency sign."),
    ("Unit", (Kind.STOCK,), None, "e.g. each, box, mL. Empty means the category's unit."),
    ("Reorder level", (Kind.STOCK,), None, "Warn when the stock falls to this number."),
    ("Quantity", (Kind.STOCK,), None, "Opening stock of a new item."),
    ("Lot number", (Kind.STOCK,), TEXT, "Lot of the opening stock."),
    (
        "Expiry date",
        (Kind.STOCK,),
        DATE,
        "Expiry of the opening stock; required if the category tracks expiry.",
    ),
    ("Seat count", (Kind.LICENSE,), None, "How many seats the licence has."),
    ("Expires on", (Kind.LICENSE,), DATE, "When the licence ends."),
    ("Notes", ALL, None, ""),
]
KIND_NAMES = {Kind.ASSET: "assets", Kind.STOCK: "stock", Kind.LICENSE: "licences"}

HEADER_FILL = PatternFill("solid", fgColor="E3EAF5")
REQUIRED_FILL = PatternFill("solid", fgColor="C7D6EE")
CUSTOM_FILL = PatternFill("solid", fgColor="FFEFC2")
BOLD = Font(bold=True)


def describe_spec(spec):
    kind = spec.get("type", "text")
    choices = ", ".join(spec.get("choices", []))
    if kind == "number":
        return "A number."
    if kind == "date":
        return "A date, e.g. 2025-08-20."
    if kind == "bool":
        return "yes or no."
    if kind == "choice" and spec.get("widget") == "combo":
        return f"Text, e.g. {choices}."
    if kind == "choice":
        return f"One of: {choices}."
    return "Text."


def custom_columns(categories):
    """
    One column per custom field label; categories with a field of the same label share it.
    A label that is also a standard column (e.g. MAC address) becomes spec:<key>.
    """
    known = {column_slug(c) for c in ItemImporter.known_columns}
    columns = {}
    for category in categories:
        for spec in category.custom_fields or []:
            header = spec_label(spec)
            if column_slug(header) in known:
                header = f"{SPEC_COLUMN_PREFIX}{spec['key']}"
            column = columns.setdefault(column_slug(header), {"header": header, "fields": []})
            column["fields"].append((category, spec))
    return list(columns.values())


def _text(cell, value):
    """Set a value that must stay text, even when it starts with '='."""
    cell.value = value
    if cell.data_type == "f":
        cell.data_type = "s"
    return cell


class _Lists:
    """A hidden sheet holding the values of the drop-down lists, one list per column."""

    def __init__(self, workbook):
        self.sheet = workbook.create_sheet("Lists")
        self.sheet.sheet_state = "hidden"
        self.count = 0

    def add(self, sheet, column, values, strict=True):
        values = list(dict.fromkeys(v for v in values if v))
        if not values:
            return
        self.count += 1
        _text(self.sheet.cell(row=1, column=self.count), sheet.cell(row=1, column=column).value)
        for row, value in enumerate(values, start=2):
            _text(self.sheet.cell(row=row, column=self.count), value)
        source = get_column_letter(self.count)
        validation = DataValidation(
            type="list",
            formula1=f"{quote_sheetname(self.sheet.title)}!${source}$2:${source}${len(values) + 1}",
            allow_blank=True,
            showErrorMessage=strict,
            errorTitle="Not in the list",
            error="Pick a value from the drop-down list.",
        )
        letter = get_column_letter(column)
        validation.add(f"{letter}2:{letter}{DROPDOWN_ROWS + 1}")
        sheet.add_data_validation(validation)


def item_example(categories, departments, locations):
    """The example workbook (bytes) for importing items of these categories."""
    categories = list(categories)
    kinds = {c.default_kind for c in categories} or set(ALL)
    standard = [c for c in STANDARD_COLUMNS if kinds & set(c[1])]
    custom = custom_columns(categories)

    wb = Workbook()
    items = wb.active
    items.title = "Items"
    guide = wb.create_sheet("Guide")
    lists = _Lists(wb)

    for index, (header, _kinds, fmt, note) in enumerate(standard, start=1):
        cell = items.cell(row=1, column=index, value=header)
        cell.font = BOLD
        cell.fill = REQUIRED_FILL if header in REQUIRED else HEADER_FILL
        if note:
            cell.comment = Comment(note, "Inventory", width=260, height=90)
        dimension = items.column_dimensions[get_column_letter(index)]
        dimension.width = 32 if header == "Name" else max(13, len(header) + 4)
        if fmt:
            dimension.number_format = fmt

    for index, column in enumerate(custom, start=len(standard) + 1):
        cell = _text(items.cell(row=1, column=index), column["header"])
        cell.font = BOLD
        cell.fill = CUSTOM_FILL
        note = "\n".join(f"{c}: {describe_spec(s)}" for c, s in column["fields"])
        cell.comment = Comment(f"Custom field, only for:\n{note}", "Inventory", width=320, height=120)
        dimension = items.column_dimensions[get_column_letter(index)]
        dimension.width = max(13, min(30, len(column["header"]) + 4))
        types = {s.get("type", "text") for _, s in column["fields"]}
        if types == {"date"}:
            dimension.number_format = DATE
        elif types <= {"text", "choice"}:
            dimension.number_format = TEXT
        if types == {"bool"}:
            lists.add(items, index, ["yes", "no"])
        elif types == {"choice"}:
            choices = [c for _, s in column["fields"] for c in s.get("choices", [])]
            strict = all(s.get("widget") != "combo" for _, s in column["fields"])
            lists.add(items, index, choices, strict=strict)

    position = {header: i for i, (header, *_rest) in enumerate(standard, start=1)}
    lists.add(items, position["Department"], [d.code for d in departments])
    lists.add(items, position["Category"], [c.name for c in categories])
    lists.add(items, position["Location"], [loc.name for loc in locations])
    if "Condition" in position:
        lists.add(items, position["Condition"], [label for _, label in Condition.choices])
    items.freeze_panes = "D2"

    _write_guide(guide, standard, categories)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _write_guide(sheet, standard, categories):
    sheet.column_dimensions["A"].width = 26
    sheet.column_dimensions["B"].width = 26
    sheet.column_dimensions["C"].width = 70
    wrap = Alignment(wrap_text=True, vertical="top")

    def line(*values, bold=False):
        sheet.append([None] * len(values))
        for cell, value in zip(sheet[sheet.max_row], values, strict=True):
            _text(cell, value)
            cell.alignment = wrap
            if bold:
                cell.font = BOLD

    sheet.append(["How to fill in this file"])
    sheet["A1"].font = Font(bold=True, size=14)
    steps = [
        "Fill in one row per item on the Items sheet. Keep the first row: it holds the column names.",
        "Department, Category and Name are required for new items; pick them from the drop-down lists.",
        "Leave Tag empty and a tag is generated. To change items that are already in the inventory, "
        "export them from the Items page, edit that file and import it back.",
        "Yellow columns are custom fields. Fill them only for items whose category has that field "
        "(see the table below) and leave the other cells empty.",
        "Dates: 2025-08-20. Numbers: digits only, without units or currency.",
        "Save the file and upload it on the Import → Items page. "
        "Nothing changes until you have checked the preview and confirmed it.",
    ]
    for number, step in enumerate(steps, start=1):
        sheet.append([f"{number}."])
        sheet.merge_cells(start_row=sheet.max_row, start_column=2, end_row=sheet.max_row, end_column=3)
        cell = sheet.cell(row=sheet.max_row, column=2, value=step)
        cell.alignment = wrap
        sheet.row_dimensions[sheet.max_row].height = 30

    sheet.append([])
    line("Column", "For", "What to enter", bold=True)
    for header, kinds, _fmt, note in standard:
        line(header, "all items" if kinds == ALL else ", ".join(KIND_NAMES[k] for k in kinds), note)

    with_fields = [c for c in categories if c.custom_fields]
    if with_fields:
        headers = {
            (c.pk, s["key"]): column["header"]
            for column in custom_columns(with_fields)
            for c, s in column["fields"]
        }
        sheet.append([])
        line("Category", "Custom field column", "What to enter", bold=True)
        for category in with_fields:
            for spec in category.custom_fields:
                note = describe_spec(spec) + (" Required." if spec.get("required") else "")
                line(str(category), headers[category.pk, spec["key"]], note)
